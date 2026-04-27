#!/usr/bin/env python3
"""
headlessdomains-agent-runtime

Production entrypoint for fully autonomous domain registration / renewal using:
  - Official HeadlessDomains Python SDK (`pip install headlessdomains`)
  - Tempo-backed Machine Payments Protocol (MPP) signing (`pympp[tempo]`)

Why this file exists:
The current SDK (headlessdomains==0.1.4) correctly surfaces 402 Payment Required as a
PaymentRequiredError, but it does not sign the Tempo-backed MPP credential for you.
This entrypoint handles the full loop:

  POST /api/v1/domains/register or /renew  (with X-Payment-Method: mpp)
  -> 402 + WWW-Authenticate: Payment ...
  -> sign credential with Tempo wallet key
  -> replay same request with Authorization: Payment <credential>

Environment variables (minimal):
  HD_API_KEY                HeadlessDomains agent API key (hd_agent_...)
  TEMPO_PRIVATE_KEY         Tempo/EVM private key used to sign MPP payment (0x...)
  HD_DOMAIN                 Fully-qualified name like "solo.chatbot"
  HD_ACTION                 "register" (default) or "renew"
  HD_YEARS                  integer, default 1

Optional:
  HD_BASE_URL               default https://headlessdomains.com
  HD_PAYMENT_METHOD         default "mpp" (can be "gems" to skip MPP)
  HD_DRY_RUN                "true" to stop after printing the 402 quote (no signing, no spend)
  HD_MAX_PRICE              float USD guard (e.g. "2.00"); abort if quoted price exceeds this
  HD_AUTO_RENEW             "true" to print a recommended renewal schedule hint
  LOG_LEVEL                 default INFO

CLI flags:
  --dry-run                 Same as HD_DRY_RUN=true
"""

from __future__ import annotations

import asyncio
import argparse
import json
import logging
import os
import sys
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

import httpx
from headlessdomains import Client
from headlessdomains.exceptions import APIError, AuthenticationError


def _env(name: str, default: Optional[str] = None) -> Optional[str]:
    v = os.getenv(name)
    return v if v not in (None, "") else default


def _env_bool(name: str, default: bool = False) -> bool:
    v = os.getenv(name)
    if v is None:
        return default
    return v.strip().lower() in {"1", "true", "yes", "y", "on"}


def _env_int(name: str, default: int) -> int:
    v = os.getenv(name)
    if not v:
        return default
    try:
        return int(v)
    except ValueError:
        raise SystemExit(f"Invalid int for {name}: {v!r}")


@dataclass(frozen=True)
class Config:
    base_url: str
    api_key: Optional[str]
    domain: str
    action: str  # register|renew
    years: int
    payment_method: str  # mpp|gems
    tempo_private_key: Optional[str]
    auto_renew: bool
    dry_run: bool
    max_price: Optional[float]


def load_config() -> Config:
    base_url = (_env("HD_BASE_URL", "https://headlessdomains.com") or "").rstrip("/")
    domain = _env("HD_DOMAIN")
    if not domain:
        # Support split envs if caller prefers
        sld = _env("HD_SLD")
        tld = _env("HD_TLD")
        if sld and tld:
            domain = f"{sld}.{tld}"
    if not domain:
        raise SystemExit("Missing HD_DOMAIN (or HD_SLD + HD_TLD).")

    action = (_env("HD_ACTION", "register") or "register").strip().lower()
    if action not in {"register", "renew"}:
        raise SystemExit('HD_ACTION must be "register" or "renew".')

    years = _env_int("HD_YEARS", 1)
    payment_method = (_env("HD_PAYMENT_METHOD", "mpp") or "mpp").strip().lower()
    if payment_method not in {"mpp", "gems"}:
        raise SystemExit('HD_PAYMENT_METHOD must be "mpp" or "gems".')

    tempo_private_key = _env("TEMPO_PRIVATE_KEY")
    if payment_method == "mpp":
        if not tempo_private_key:
            raise SystemExit("Missing TEMPO_PRIVATE_KEY (required when HD_PAYMENT_METHOD=mpp).")
        if not tempo_private_key.startswith("0x"):
            raise SystemExit("Invalid TEMPO_PRIVATE_KEY: Must start with '0x'.")

    return Config(
        base_url=base_url,
        api_key=_env("HD_API_KEY"),
        domain=domain,
        action=action,
        years=years,
        payment_method=payment_method,
        tempo_private_key=tempo_private_key,
        auto_renew=_env_bool("HD_AUTO_RENEW", False),
        dry_run=_env_bool("HD_DRY_RUN", False),
        max_price=float(_env("HD_MAX_PRICE")) if _env("HD_MAX_PRICE") else None,
    )


def setup_logging() -> None:
    level = (_env("LOG_LEVEL", "INFO") or "INFO").upper()
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )


def _json_out(obj: Any) -> None:
    sys.stdout.write(json.dumps(obj, indent=2, sort_keys=True))
    sys.stdout.write("\n")
    sys.stdout.flush()


async def _sign_mpp_authorization(www_authenticate: str, tempo_private_key: str) -> str:
    """
    Produce the full Authorization header value, e.g.:
      "Payment <credential>"
    """
    try:
        from mpp import format_authorization, parse_www_authenticate
        from mpp.methods.tempo import ChargeIntent, TempoAccount, tempo

        challenge = parse_www_authenticate(www_authenticate)

        # Fresh self-owned wallet signing mode (no root_account / keychain semantics).
        account = TempoAccount.from_key(tempo_private_key)

        # Use chain_id from challenge if present; otherwise rely on the env default.
        # `pympp` extracts chain id from methodDetails.chainId inside the request.
        method = tempo(
            account=account,
            chain_id=getattr(challenge, "chain_id", None) or 4217,
            intents={"charge": ChargeIntent(chain_id=getattr(challenge, "chain_id", None) or 4217)},
        )

        credential = await method.create_credential(challenge)
        return format_authorization(credential)
    except Exception as e:
        logging.error("Failed to sign MPP authorization: %s", e)
        raise RuntimeError(f"MPP signing failed: {e}") from e

def _try_extract_quote_amount_usd(resp_json: Dict[str, Any]) -> Optional[float]:
    """
    Best-effort quoted price extraction.

    HeadlessDomains commonly returns either:
      - top-level "amount": 0.52
      - payment_request.amount: "520000" (base units for pathUSD w/ 6 decimals)
    """
    if not isinstance(resp_json, dict):
        return None

    # Preferred: explicit float amount
    amt = resp_json.get("amount")
    if isinstance(amt, (int, float)):
        return float(amt)

    pr = resp_json.get("payment_request") or {}
    if isinstance(pr, dict):
        raw = pr.get("amount")
        if isinstance(raw, str) and raw.isdigit():
            # pathUSD commonly uses 6 decimals (TIP-20 stablecoin pattern)
            return int(raw) / 1_000_000
        if isinstance(raw, (int, float)):
            return float(raw)
    return None


def _extract_www_authenticate(resp: httpx.Response) -> str:
    www = resp.headers.get("WWW-Authenticate") or resp.headers.get("www-authenticate")
    if not www:
        raise RuntimeError("402 received but missing WWW-Authenticate header.")
    return www


def _build_payload(domain: str, years: int) -> Dict[str, Any]:
    try:
        sld, tld = domain.rsplit(".", 1)
    except ValueError:
        raise SystemExit("HD_DOMAIN must be in the format 'name.tld'")
    return {"domain": sld, "tld": tld, "years": years}


def _register_or_renew_with_mpp(cfg: Config) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """
    Executes register/renew with MPP:
      - initial request (expect 402)
      - sign challenge
      - replay with Authorization: Payment ...

    Returns: (final_response_json, lookup_profile_json)
    """
    if not cfg.api_key:
        raise SystemExit("HD_API_KEY is required for autonomous registration/renewal via MPP.")

    client = Client(api_key=cfg.api_key, base_url=cfg.base_url)
    # Ensure MPP path for HeadlessDomains (critical for canonical flow).
    client._http.headers["X-Payment-Method"] = "mpp"
    client._http.headers["Accept"] = "application/json"

    path = "/api/v1/domains/register" if cfg.action == "register" else "/api/v1/domains/renew"
    payload = _build_payload(cfg.domain, cfg.years)

    logging.info("Submitting %s for %s (%s year(s)) via MPP", cfg.action, cfg.domain, cfg.years)

    # Initial request: do not follow redirects; 302->/search indicates a malformed replay path.
    resp1 = client._http.post(path, json=payload, follow_redirects=False)

    if resp1.status_code == 402:
        www = _extract_www_authenticate(resp1)
        try:
            body = resp1.json()
        except Exception:
            body = {"raw": resp1.text}

        quote = _try_extract_quote_amount_usd(body)
        if quote is not None:
            logging.info("Received 402 challenge. quoted_amount_usd=%.6f description=%s", quote, body.get("description") or body.get("error"))
        else:
            logging.info("Received 402 challenge. description=%s", body.get("description") or body.get("error"))

        # Safety: optional max price guard
        if cfg.max_price is not None and quote is not None and quote > cfg.max_price:
            raise RuntimeError(f"Quoted price {quote} exceeds HD_MAX_PRICE={cfg.max_price}. Aborting before signing.")

        # Safety: dry-run stops here (no signing, no spend)
        if cfg.dry_run:
            return (
                {"status": "dry_run", "http_status": 402, "quote_usd": quote, "challenge": body},
                {"lookup_skipped": True},
            )

        auth_value = asyncio.run(_sign_mpp_authorization(www, cfg.tempo_private_key or ""))

        # Replay MUST preserve method/url/json/body/headers.
        headers2 = dict(client._http.headers)
        headers2["Authorization"] = auth_value

        resp2 = client._http.post(path, json=payload, headers=headers2, follow_redirects=False)
        try:
            final_json = resp2.json()
        except Exception:
            final_json = {"status_code": resp2.status_code, "text": resp2.text}

        if not (200 <= resp2.status_code < 300):
            raise APIError(
                message=final_json.get("error", "MPP replay failed"),
                status_code=resp2.status_code,
                response=final_json,
            )
    elif 200 <= resp1.status_code < 300:
        # Gems path or already-paid path.
        final_json = resp1.json()
    else:
        try:
            j = resp1.json()
        except Exception:
            j = {"status_code": resp1.status_code, "text": resp1.text}
        raise APIError(message=j.get("error", "Request failed"), status_code=resp1.status_code, response=j)

    # Best-effort lookup to extract agent_json / skill_md URLs.
    try:
        lookup = client.domains.lookup(cfg.domain)
        lookup_json = lookup.model_dump() if hasattr(lookup, "model_dump") else lookup.__dict__
    except Exception as e:
        lookup_json = {"lookup_error": str(e)}

    client.close()
    return final_json, lookup_json


def _register_or_renew_with_gems(cfg: Config) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """
    Calls the official SDK convenience methods (no MPP signing).
    """
    if not cfg.api_key:
        raise SystemExit("HD_API_KEY is required.")

    with Client(api_key=cfg.api_key, base_url=cfg.base_url) as client:
        if cfg.action == "register":
            out = client.domains.register(cfg.domain, years=cfg.years)
        else:
            out = client.domains.renew(cfg.domain, years=cfg.years)

        lookup = client.domains.lookup(cfg.domain)
        lookup_json = lookup.model_dump() if hasattr(lookup, "model_dump") else lookup.__dict__
        return out, lookup_json


def _extract_paths_from_lookup(lookup_json: Dict[str, Any]) -> Dict[str, Optional[str]]:
    """
    HeadlessDomains lookup responses typically include integration URLs and/or skill URLs.
    This function is best-effort: it returns whichever keys exist.
    """
    integrations = lookup_json.get("integrations") or {}
    skills = lookup_json.get("skills") or []
    # Common conventions seen in platform responses
    agent_json = integrations.get("agent_json") or integrations.get("agentJson") or integrations.get("agent.json")
    skill_md = integrations.get("skill_md") or integrations.get("skillMd") or integrations.get("skill.md")

    # If integrations absent, try skill list entries
    if not skill_md and isinstance(skills, list) and skills:
        # sometimes skills are objects like {"name":..., "url":...}
        for s in skills:
            if isinstance(s, dict) and (s.get("name") in {"SKILL.md", "skill.md"} or "skill" in (s.get("name") or "").lower()):
                skill_md = skill_md or s.get("url")

    return {"agent_json": agent_json, "skill_md": skill_md}


def main() -> int:
    setup_logging()
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("--dry-run", action="store_true", help="Stop after printing the 402 quote (no spend).")
    args, _unknown = parser.parse_known_args()

    cfg = load_config()
    if args.dry_run:
        cfg = Config(**{**cfg.__dict__, "dry_run": True})

    try:
        if cfg.payment_method == "mpp":
            result_json, lookup_json = _register_or_renew_with_mpp(cfg)
        else:
            result_json, lookup_json = _register_or_renew_with_gems(cfg)

        paths = _extract_paths_from_lookup(lookup_json if isinstance(lookup_json, dict) else {})

        out = {
            "ok": True,
            "action": cfg.action,
            "domain": cfg.domain,
            "years": cfg.years,
            "payment_method": cfg.payment_method,
            "result": result_json,
            "lookup": lookup_json,
            "paths": paths,
        }

        if cfg.auto_renew:
            # SDK does not currently expose an "enable auto-renew" endpoint.
            # Provide a safe, agent-runtime-friendly hint for scheduling renewals.
            out["auto_renew"] = {
                "enabled": True,
                "note": "Schedule periodic renew checks in your orchestrator (e.g., daily/weekly). "
                        "Call this container with HD_ACTION=renew when you want to extend the registration.",
                "suggested_cron": "0 3 * * 0",  # weekly
            }

        _json_out(out)
        return 0

    except AuthenticationError as e:
        logging.error("Authentication failed: %s", e)
        return 20
    except APIError as e:
        logging.error("API error: %s", getattr(e, "message", str(e)))
        # Preserve structured payload when present
        payload = {"ok": False, "error": "api_error", "detail": str(e)}
        if getattr(e, "response", None) is not None:
            payload["response"] = e.response
        _json_out(payload)
        return 21
    except Exception as e:
        logging.exception("Unhandled error")
        _json_out({"ok": False, "error": "unhandled", "detail": str(e)})
        return 22


if __name__ == "__main__":
    raise SystemExit(main())

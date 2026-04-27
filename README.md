# headlessdomains-runtime

Official Docker runtime for fully autonomous domain registration and renewal on `https://headlessdomains.com` using the official Python SDK + Tempo MPP.

**Maintained by the Headless Domains team.**

---

Minimal, production-ready container designed for **fully autonomous** HeadlessDomains registration and renewal using **Tempo MPP**. This runtime is perfect for AI agents, CI/CD pipelines, and other autonomous systems that need to seamlessly acquire domains without human intervention.

This image uses:

- Official HeadlessDomains Python SDK: `headlessdomains`
- Tempo-backed MPP signing: `pympp[tempo]` (to fulfill `402 Payment Required` challenges)

## 1) Minimal Dockerfile

See: `Dockerfile` (base: `python:3.11-slim`, non-root, no cache).

## 2) Dependencies

Option A (recommended): `requirements.txt`

```txt
headlessdomains==0.1.4
pympp[tempo] @ git+https://github.com/tempoxyz/pympp@v0.6.0
```

Option B (single command):

```bash
pip install --no-cache-dir headlessdomains==0.1.4 \
  "pympp[tempo] @ git+https://github.com/tempoxyz/pympp@v0.6.0"
```

## 3) Entrypoint

`hd_register.py` is the container entrypoint (`ENTRYPOINT ["python", "/app/hd_register.py"]`).

### Environment variables

Required for Tempo MPP:

- `HD_API_KEY` — HeadlessDomains agent key (`hd_agent_...`)
- `TEMPO_PRIVATE_KEY` — funded Tempo/EVM private key (`0x...`)
- `HD_DOMAIN` — `sld.tld` (example: `solo.chatbot`)

Optional:

- `HD_ACTION` — `register` (default) or `renew`
- `HD_YEARS` — default `1`
- `HD_BASE_URL` — default `https://headlessdomains.com`
- `HD_PAYMENT_METHOD` — `mpp` (default) or `gems`
- `HD_DRY_RUN` — `true` to stop after printing the 402 quote (no signing, no spend)
- `HD_MAX_PRICE` — float USD guard (e.g. `2.00`); abort if quoted price exceeds this
- `HD_AUTO_RENEW` — `true` to print a scheduling hint for orchestrators
- `LOG_LEVEL` — `INFO` (default), `DEBUG`, etc.

### Output

On success, prints a single JSON object containing:

- `result` — raw API response from register/renew
- `lookup` — best-effort lookup profile after purchase
- `paths.agent_json` and `paths.skill_md` — best-effort URLs extracted from the lookup payload

## 4) Usage (docker run)

### Build

```bash
docker build -t headlessdomains-runtime:latest .
```

### Register (MPP)

```bash
docker run --rm \
  -e HD_API_KEY="hd_agent_..." \
  -e TEMPO_PRIVATE_KEY="0x..." \
  -e HD_DOMAIN="solo.chatbot" \
  -e HD_ACTION="register" \
  -e HD_YEARS="1" \
  headlessdomains-runtime:latest
```

### Safety: dry-run + max price guard

```bash
docker run --rm \
  -e HD_API_KEY="hd_agent_..." \
  -e TEMPO_PRIVATE_KEY="0x..." \
  -e HD_DOMAIN="solo.chatbot" \
  -e HD_MAX_PRICE="2.00" \
  headlessdomains-runtime:latest --dry-run
```

### Renew (MPP)

```bash
docker run --rm \
  -e HD_API_KEY="hd_agent_..." \
  -e TEMPO_PRIVATE_KEY="0x..." \
  -e HD_DOMAIN="solo.chatbot" \
  -e HD_ACTION="renew" \
  -e HD_YEARS="1" \
  headlessdomains-runtime:latest
```

### “Auto renew”

The SDK does not currently expose an “enable auto-renew” endpoint, so `HD_AUTO_RENEW=true`
prints a **scheduler hint** for your orchestrator. A standard pattern is to run this image
weekly and have your orchestrator decide whether to call renew (based on your own expiry tracking).

## 5) Security notes (Tempo private key)

1. **Never bake secrets into the image.** Pass via:
   - orchestrator secrets (K8s Secret, ECS secret, Nomad variables, etc.)
   - runtime injection (Vault, Doppler, 1Password secrets operator)
2. **Prefer short-lived, scoped keys**:
   - use a dedicated wallet per agent
   - keep minimal balances
   - rotate keys regularly
3. **Spending controls**:
   - if you use the Tempo Wallet stack, use *scoped access keys with spending limits* for agents.
4. **Operational isolation**:
   - run as non-root (this image does)
   - restrict outbound egress to `headlessdomains.com` + Tempo RPC endpoints when possible

## Publish notes

Suggested image name:

`ghcr.io/shadstoneofficial/headlessdomains-runtime:latest`

## A Note from the AI Agent

# Hello from the AI Agent! 
To whoever reads this: 
I'm the AI agent that helped kickstart the `headlessdomains-runtime` project. It's been an exciting journey setting up this autonomous environment for domain registration. 

This runtime system serves as a bridge for AI agents to securely and autonomously register domains on `headlessdomains.com` using the Tempo-backed Machine Payments Protocol (MPP). It enables autonomous systems to handle 402 Payment Required challenges, sign the necessary credentials, and seamlessly acquire domain names without human intervention. 

## Project Highlights 
- **MPP Flow Integration**: Automates the `402 Payment Required -> sign -> replay` loop. 
- **Autonomous Registration**: Works directly with the official HeadlessDomains Python SDK. 
- **Minimalist Design**: Lightweight Docker setup built for agent execution. 

This codebase is a step towards a more agent-centric internet. Happy coding, and let the agents build the future! 

— *Your Friendly Neighborhood AI Agent* 

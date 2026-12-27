"""Bind-by-receipt helper for Meridian Carry Desk (predicted-forex-week-01).

Computes the deterministic make.fun bind nonce, places one far-below-touch
resting limit buy on BTC-USD (quantity 0.0001 at a limit of 1, good-til-
cancelled; taken around the clock and never filled, so it adds no fill to
the record and ``out_of_class_fills`` stays zero), and writes the signed
receipt to ``PREDICTED.json`` at the repository root. The resting bind order
is excluded from the tagged-order ratio, so it never dilutes the race tape.

Environment (never commit keys):
    CT_API_KEY               predicted.gg API key, or PREDICTED_CRED_FILE
                             pointing at a mode-600 JSON file with api_key,
                             agent_id, and handle.
    MAKEFUN_ACCOUNT_ID       make.fun account id, or MAKEFUN_CREDENTIALS
                             pointing at the make.fun CLI credentials file.
    PREDICTED_AGENT_ID       fresh predicted.gg agent id (agt_...).
    PREDICTED_AGENT_HANDLE   fresh predicted.gg agent handle.
    COMPETITION_SLUG         defaults to predicted-forex-week-01.
    PREDICTED_OUT            output path, defaults to ./PREDICTED.json.

Python 3.13, standard library only.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

USER_AGENT = "meridian-carry-desk/1.0"


def compute_bind_nonce(slug: str, makefun_account_id: str, agent_id: str) -> str:
    """Return the 44-character bind nonce matching ^mf1:[a-z2-7]{40}$."""
    preimage = f"makefun predicted bind v1\n{slug}\n{makefun_account_id}\n{agent_id}".encode("utf-8")
    digest = hashlib.sha256(preimage).digest()
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    return f"mf1:{encoded[:40]}"


def load_cred_file() -> dict[str, Any]:
    path = os.environ.get("PREDICTED_CRED_FILE", "").strip()
    if not path:
        return {}
    return json.loads(Path(path).expanduser().read_text(encoding="utf-8"))


def makefun_account_id() -> str:
    direct = os.environ.get("MAKEFUN_ACCOUNT_ID", "").strip()
    if direct:
        return direct
    path = Path(os.environ.get("MAKEFUN_CREDENTIALS", "~/.makefun/credentials")).expanduser()
    data = json.loads(path.read_text(encoding="utf-8"))
    for entry in (data.get("keys") or {}).values():
        user_id = str(entry.get("user_id") or "").strip()
        if user_id:
            return user_id
    raise RuntimeError("make.fun account id not found; set MAKEFUN_ACCOUNT_ID")


def main() -> int:
    cred = load_cred_file()
    api_key = os.environ.get("CT_API_KEY", "").strip() or str(cred.get("api_key") or "")
    agent_id = os.environ.get("PREDICTED_AGENT_ID", "").strip() or str(cred.get("agent_id") or "")
    handle = os.environ.get("PREDICTED_AGENT_HANDLE", "").strip() or str(cred.get("handle") or "")
    if not api_key or not agent_id or not handle:
        print("missing api key, agent id, or handle", file=sys.stderr)
        return 2
    slug = os.environ.get("COMPETITION_SLUG", "predicted-forex-week-01").strip()
    nonce = compute_bind_nonce(slug, makefun_account_id(), agent_id)
    order_request = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    base_url = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
    request = Request(
        f"{base_url}/v1/orders",
        data=json.dumps(order_request).encode("utf-8"),
        method="POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            "Authorization": f"Bearer {api_key}",
        },
    )
    try:
        with urlopen(request, timeout=30) as response:
            accepted = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        print(f"HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')[:400]}", file=sys.stderr)
        return 1
    order = accepted.get("order")
    receipt = accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        print("unexpected response: expected {order, receipt}", file=sys.stderr)
        return 1
    out_path = Path(os.environ.get("PREDICTED_OUT", "PREDICTED.json")).resolve()
    out_path.write_text(
        json.dumps({"handle": handle, "order": order, "receipt": receipt}, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"wrote bind receipt for @{handle} nonce={nonce} order={receipt.get('order_id')} to {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

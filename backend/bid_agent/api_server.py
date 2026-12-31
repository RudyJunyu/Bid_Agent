"""Programmatic uvicorn entry with trusted reverse-proxy header configuration.

Exec-form Docker CMD cannot expand shell variables; starting uvicorn in Python
lets ``BID_FORWARDED_ALLOW_IPS`` control which proxy IPs' ``X-Forwarded-For`` is
trusted so per-IP login throttling sees real client IPs behind Nginx.
"""
from __future__ import annotations

import os

import uvicorn


def main() -> None:
    uvicorn.run(
        'bid_agent.main:app',
        host=os.getenv('BID_API_HOST', '0.0.0.0').strip() or '0.0.0.0',
        port=int(os.getenv('BID_API_PORT', '8000')),
        workers=int(os.getenv('BID_API_WORKERS', '1') or '1'),
        proxy_headers=True,
        forwarded_allow_ips=os.getenv('BID_FORWARDED_ALLOW_IPS', '127.0.0.1').strip() or '127.0.0.1',
    )


if __name__ == '__main__':
    main()

import httpx
from opensandbox.config import ConnectionConfigSync
from datetime import timedelta
SANDBOX_CONFIG = ConnectionConfigSync(
    domain="http://192.168.109.130:8080",
    use_server_proxy=True,
    request_timeout=timedelta(seconds=60),
    transport=httpx.HTTPTransport(limits=httpx.Limits(max_connections=20)),
)

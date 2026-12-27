import uvicorn

from taskflow.api.app import create_app
from taskflow.config import Settings
from taskflow.observability.logs import configure_logging

if __name__ == "__main__":
    configure_logging()
    settings = Settings()
    uvicorn.run(
        create_app(),
        host=settings.api_host,
        port=settings.api_port,
        log_config=None,  # keep our JSON logging
        # Uvicorn would believe any program on this machine, which could then dodge the login limit.
        proxy_headers=bool(settings.trusted_proxies),
        forwarded_allow_ips=settings.trusted_proxies,
        access_log=False,  # its lines include query strings; RequestLogMiddleware replaces it
    )

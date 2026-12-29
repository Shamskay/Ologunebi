import os

bind = "0.0.0.0:8000"
workers = int(os.environ.get("GUNICORN_WORKERS", "4"))
worker_class = "sync"
worker_connections = 1000
max_requests = 1000
max_requests_jitter = 50
timeout = 30
keepalive = 2

# Logging
accesslog = "/var/log/ologunebi/gunicorn_access.log"
errorlog = "/var/log/ologunebi/gunicorn_error.log"
loglevel = "info"

# Process naming
proc_name = "ologunebi_gunicorn"

# Server mechanics
daemon = False
pidfile = "/var/run/ologunebi/gunicorn.pid"
user = "www-data"
group = "www-data"

# SSL (terminated at Nginx, not here)
# forward_allow_ips = "*"

# Django WSGI module
wsgi_module = "core.wsgi:application"

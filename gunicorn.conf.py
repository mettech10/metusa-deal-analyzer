import os

# Railway (and the old Render service) inject PORT. Bind on all interfaces
# before workers import app.py: playwright, pdfkit and the rest of the
# monolith are heavy, and a healthcheck that arrives during that import
# must still find a listening socket. preload_app=False keeps the master
# process small until the fork.
# WEB_CONCURRENCY defaults to 2. Set it to 1 if the service is near its
# memory limit (Chromium via Playwright is the heavy part).
bind = f"0.0.0.0:{os.environ.get('PORT', '8000')}"
workers = int(os.environ.get("WEB_CONCURRENCY", "2"))
threads = int(os.environ.get("GUNICORN_THREADS", "4"))
timeout = int(os.environ.get("GUNICORN_TIMEOUT", "120"))
graceful_timeout = 30
preload_app = False
accesslog = "-"
errorlog = "-"
loglevel = "info"

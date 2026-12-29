# Ologunebi Signature Kitchen - Production Deployment Guide

## Prerequisites (Production Server - Linux)

1. **Python 3.10+** with virtualenv
2. **MySQL 8.0+** database server
3. **Nginx** reverse proxy
4. **Certbot** for SSL certificates
5. **systemd** for service management

## Deployment Steps

### 1. Server Setup

```bash
# Create application user
sudo adduser --system --group www-data

# Create application directory
sudo mkdir -p /var/www/ologunebi_signature_kitchen
sudo chown www-data:www-data /var/www/ologunebi_signature_kitchen

# Install dependencies
sudo apt update
sudo apt install -y python3-pip python3-venv nginx mysql-client certbot
```

### 2. Deploy Application

```bash
# Clone/copy project to server
sudo cp -r /path/to/ologunebi_signature_kitchen /var/www/
sudo chown -R www-data:www-data /var/www/ologunebi_signature_kitchen

# Create virtual environment
sudo -u www-data python3 -m venv /var/www/ologunebi_signature_kitchen/venv
sudo -u www-data /var/www/ologunebi_signature_kitchen/venv/bin/pip install -r requirements.txt

# Copy environment file
sudo cp .env.example /var/www/ologunebi_signature_kitchen/.env
sudo nano /var/www/ologunebi_signature_kitchen/.env  # Edit with production values

# Run migrations and collectstatic
sudo -u www-data /var/www/ologunebi_signature_kitchen/venv/bin/python manage.py migrate
sudo -u www-data /var/www/ologunebi_signature_kitchen/venv/bin/python manage.py collectstatic --noinput

# Create superuser
sudo -u www-data /var/www/ologunebi_signature_kitchen/venv/bin/python manage.py createsuperuser
```

### 3. Configure Gunicorn

```bash
# Copy gunicorn config
sudo cp gunicorn_config.py /var/www/ologunebi_signature_kitchen/

# Copy systemd service
sudo cp ologunebi.service /etc/systemd/system/ologunebi.service

# Enable and start service
sudo systemctl daemon-reload
sudo systemctl enable ologunebi
sudo systemctl start ologunebi
sudo systemctl status ologunebi
```

### 4. Configure Nginx

```bash
# Copy nginx config
sudo cp nginx_ologunebi.conf /etc/nginx/sites-available/ologunebi
sudo ln -s /etc/nginx/sites-available/ologunebi /etc/nginx/sites-enabled/
sudo rm -f /etc/nginx/sites-enabled/default

# Test and reload nginx
sudo nginx -t
sudo systemctl reload nginx

# Obtain SSL certificate
sudo certbot --nginx -d yourdomain.com -d www.yourdomain.com
```

### 5. Database Backups

```bash
# Copy backup script
sudo cp backup_db.sh /usr/local/bin/backup_db.sh
sudo chmod +x /usr/local/bin/backup_db.sh

# Set up daily cron job (runs at 2 AM)
(crontab -l 2>/dev/null; echo "0 2 * * * /usr/local/bin/backup_db.sh") | crontab -

# Verify cron
crontab -l
```

### 6. Environment Variables (.env)

Update `/var/www/ologunebi_signature_kitchen/.env` with production values:

```env
DJANGO_SECRET_KEY=<generate-with-django-secret-key>
DJANGO_DEBUG=False
DJANGO_ALLOWED_HOSTS=yourdomain.com,www.yourdomain.com
DB_PASSWORD=<your-secure-db-password>
EMAIL_HOST=smtp.yourprovider.com
EMAIL_HOST_USER=<your-email>
EMAIL_HOST_PASSWORD=<your-email-password>
SECURE_SSL_REDIRECT=True
SESSION_COOKIE_SECURE=True
CSRF_COOKIE_SECURE=True
CSRF_TRUSTED_ORIGINS=https://yourdomain.com,https://www.yourdomain.com
```

### 7. Windows Development Backup (PowerShell)

```powershell
# Run manually or schedule with Task Scheduler
.\backup_db.ps1
```

### 8. Maintenance Commands

```bash
# View logs
sudo journalctl -u ologunebi -f
sudo tail -f /var/log/ologunebi/gunicorn_error.log
sudo tail -f /var/log/nginx/error.log

# Restart after code changes
sudo systemctl restart ologunebi
sudo systemctl reload nginx

# Check service status
sudo systemctl status ologunebi
sudo systemctl status nginx
```

## Security Checklist

- [ ] `DJANGO_SECRET_KEY` is strong and unique
- [ ] `DEBUG=False` in production
- [ ] `ALLOWED_HOSTS` contains only your domains
- [ ] Database password is set and not empty
- [ ] SSL certificate installed via Certbot
- [ ] `SECURE_SSL_REDIRECT=True`
- [ ] `SESSION_COOKIE_SECURE=True`
- [ ] `CSRF_COOKIE_SECURE=True`
- [ ] Firewall allows only ports 80, 443, 22 (SSH)
- [ ] Database backups are scheduled and tested
- [ ] `collectstatic` has been run

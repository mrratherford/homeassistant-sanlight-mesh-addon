FROM python:3.12-alpine

# hadolint ignore=DL3018
RUN apk add --no-cache \
    bash \
    bluez \
    bluez-deprecated \
    dbus \
    kmod

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY app /app/app
COPY run.sh /run.sh
RUN chmod +x /run.sh

CMD ["/run.sh"]

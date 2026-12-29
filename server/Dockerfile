FROM python:3.12-slim

WORKDIR /srv/opengolf
COPY server/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY extract_course.py ./extract_course.py
COPY server/__init__.py ./server/__init__.py
COPY server/stats_store.py ./server/stats_store.py
COPY server/paid_courses.py ./server/paid_courses.py
COPY server/garmin_models.py ./server/garmin_models.py
COPY server/drawn.py ./server/drawn.py
COPY server/drawn ./server/drawn
COPY server/app.py ./server/app.py

RUN mkdir -p /tmp/opengolf-cache
ENV OPENGOLF_CACHE_DIR=/tmp/opengolf-cache
ENV PORT=8080
EXPOSE 8080

CMD ["sh", "-c", "gunicorn -w 1 --threads 8 -t 90 -b 0.0.0.0:${PORT} server.app:wsgi_app"]

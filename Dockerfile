FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt

COPY server.py .
COPY board_api.py .
COPY village_notice_api.py .
COPY village_auth_api.py .
COPY village_fish_api.py .
COPY village_home_api.py .
COPY village_garden_api.py .
COPY public ./public

ENV PORT=8080

EXPOSE 8080

CMD ["python", "server.py"]

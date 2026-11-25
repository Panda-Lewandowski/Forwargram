# Utilise une image Python légère
FROM python:3.10-slim

# Crée un dossier pour l'app
WORKDIR /app

# Copie les fichiers
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./
COPY rss_feeds_news.txt rss_feeds_think.txt ./
WORKDIR /app

# Lance le script
CMD ["python", "start.py"]

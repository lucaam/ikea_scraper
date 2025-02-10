# Usa un'immagine base di Python (ad esempio la 3.9-slim)
FROM python:3.9-slim

# Imposta la directory di lavoro nell'immagine
WORKDIR /app

# Copia il file di configurazione delle dipendenze
COPY requirements.txt /app/

# Installa le dipendenze
RUN pip install --no-cache-dir -r requirements.txt

# Copia tutti i file del progetto nella directory di lavoro
COPY . /app/

# Espone la porta su cui l'app funzionerà (ad esempio la 5000 per Flask)
EXPOSE 5000

# Imposta la variabile di ambiente per evitare la scrittura dei file pyc
ENV PYTHONDONTWRITEBYTECODE 1

# Imposta la variabile di ambiente per ottimizzare l'uso della memoria
ENV PYTHONUNBUFFERED 1

# Imposta la variabile di ambiente per Flask
ENV FLASK_APP=main.py
ENV FLASK_RUN_HOST=0.0.0.0

# Avvia l'app quando il container viene eseguito
CMD ["flask", "run"]
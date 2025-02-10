# IKEA Tracker

Un'applicazione Flask che esegue la scansione del sito IKEA per determinati prodotti e invia notifiche tramite Telegram quando un prodotto è disponibile a un prezzo scontato.

## Funzionalità principali

- Monitora i prodotti specificati dall'utente.
- Esegue scansioni regolari per verificare la disponibilità di prodotti con sconto.
- Invia notifiche Telegram con i dettagli del prodotto e il link per acquistarlo.
- Visualizza le statistiche delle scansioni precedenti.
- Permette la configurazione di parametri come il token di Telegram, l'ID chat e l'intervallo di scansione.

## Requisiti

- Python 3.9+
- Docker (opzionale, per eseguire in container)
- Un bot Telegram e il relativo token

## Configurazione

### Configurazione Telegram

1. Crea un bot su Telegram seguendo la guida di [BotFather](https://core.telegram.org/bots#botfather).
2. Ottieni il token del bot e l'ID della chat (puoi ottenere l'ID della chat utilizzando [questa guida](https://stackoverflow.com/questions/32553178/how-to-get-a-telegram-user-id)).
3. Aggiungi il token e l'ID della chat nel file `config.json`.

### Intervallo di scansione

Modifica l'intervallo di scansione nel file `config.json` per determinare ogni quanto tempo l'app eseguirà una scansione.

### Esegui l'app

1. Per eseguire l'app in locale:

   ```bash
   python app.py
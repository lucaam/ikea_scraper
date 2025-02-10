import logging
import sqlite3
import time
import requests
import json
from flask import Flask, render_template, request, redirect, url_for, flash
import threading
from datetime import datetime, timedelta

app = Flask(__name__)
app.secret_key = 'supersecretkey'

db_file = "ikea_tracker.db"
config_file = "config.json"
products_file = "products.json"

# Configurazione del logger
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger()

# Funzione per inizializzare il database
def init_db():
    conn = sqlite3.connect(db_file)
    cursor = conn.cursor()
    cursor.execute('''CREATE TABLE IF NOT EXISTS scans (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        date TEXT,
                        product TEXT,
                        status TEXT,
                        notification TEXT,
                        price TEXT,
                        description TEXT,
                        product_link TEXT,
                        discount_reason TEXT)''')
    conn.commit()
    conn.close()

init_db()

# Funzione per caricare i dati JSON
def load_json(file_path):
    try:
        with open(file_path, 'r') as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return [] if file_path == products_file else {}

# Funzione per salvare i dati JSON
def save_json(file_path, data):
    with open(file_path, 'w') as f:
        json.dump(data, f, indent=4)

# Funzione per inviare messaggi testuali a Telegram
def send_telegram_message(message, photo_url=None):
    config = load_json(config_file)
    BOT_TOKEN = config.get('telegram', {}).get('token', '')
    CHAT_ID = config.get('telegram', {}).get('chat_id', '')

    if BOT_TOKEN and CHAT_ID:
        if photo_url:
            # Se c'è un'immagine, inviamo prima la foto con la descrizione come didascalia
            url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"
            data = {
                "chat_id": CHAT_ID,
                "photo": photo_url,
                "caption": message,
                "parse_mode": "Markdown"
            }
            requests.post(url, data=data)
        else:
            # Se non c'è immagine, inviamo solo il messaggio di testo
            url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
            data = {
                "chat_id": CHAT_ID,
                "text": message,
                "parse_mode": "Markdown"
            }
            requests.post(url, data=data)

# Funzione per salvare il risultato della scansione
def save_scan_result(product, status, notification, price=None, description=None, product_link=None, discount_reason=None):
    conn = sqlite3.connect(db_file)
    cursor = conn.cursor()
    cursor.execute("""INSERT INTO scans (date, product, status, notification, price, description, product_link, discount_reason)
                      VALUES (datetime('now'), ?, ?, ?, ?, ?, ?, ?)""", 
                   (product, status, notification, price, description, product_link, discount_reason))
    conn.commit()
    conn.close()

# Funzione per verificare se un prodotto è già stato notificato
def is_product_notified(product):
    conn = sqlite3.connect(db_file)
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM scans WHERE product = ? AND notification = 'Inviata'", (product,))
    result = cursor.fetchone()
    conn.close()
    return result is not None

# Funzione per controllare se un prodotto è stato recentemente scannerizzato
def was_product_recently_scanned(product, minutes=10):
    conn = sqlite3.connect(db_file)
    cursor = conn.cursor()
    cursor.execute("SELECT date FROM scans WHERE product = ? ORDER BY date DESC LIMIT 1", (product,))
    result = cursor.fetchone()
    conn.close()
    
    if result:
        last_scan_time = datetime.strptime(result[0], "%Y-%m-%d %H:%M:%S")
        time_diff = datetime.now() - last_scan_time
        return time_diff < timedelta(minutes=minutes)
    return False

# Funzione per segnare che un prodotto è stato notificato
def save_notified_product(product):
    conn = sqlite3.connect(db_file)
    cursor = conn.cursor()
    cursor.execute("""INSERT INTO scans (date, product, status, notification)
                      VALUES (datetime('now'), ?, ?, ?)""", 
                   (product, 'Trovato', 'Inviata'))
    conn.commit()
    conn.close()

# Funzione per fare la scansione dell'IKEA e inviare notifiche
def scan_ikea():
    config = load_json(config_file)
    SCAN_INTERVAL = config.get("scan_interval", 600)
    base_url = "https://web-api.ikea.com/circular/circular-asis/offers/public/it/it"

    while True:
        WATCHED_PRODUCTS = load_json(products_file)

        for product in WATCHED_PRODUCTS:
            try:
                logger.info(f"Inizio scansione per il prodotto: {product}")
                
                search_url = f"{base_url}?size=32&stores=456&search={product}&page=0"
                response = requests.get(search_url, timeout=10)

                if response.status_code == 200:
                    data = response.json()
                    if data.get("content"):
                        found = False
                        for item in data["content"]:
                            if item["title"].lower() == product.lower():
                                product_id = item["id"]
                                product_link = f"https://www.ikea.com/it/it/circular/second-hand/#/torino/{product_id}"
                                product_images = item.get("images", [])
                                product_image = product_images[0] if product_images else ""  # Prendiamo la prima immagine se esiste
                                price = item.get("price", "")
                                description = item.get("description", "")
                                discount_reason = item.get("reasonDiscount", "")

                                message = (
                                    f"🎉 *Prodotto trovato:* {item['title']} \n"
                                    f"📦 *Descrizione:* {description} \n"
                                    f"💶 *Prezzo:* €{price} \n"
                                    f"🔗 *[Link al prodotto]({product_link})* \n"
                                    f"🚨 *Motivo Sconto:* {discount_reason}"
                                )

                                if not was_product_recently_scanned(product, minutes=10):
                                    if not is_product_notified(product):
                                        send_telegram_message(message, product_image)
                                            
                                        save_notified_product(product)
                                        save_scan_result(product, "Trovato", "Inviata", price, description, product_link, discount_reason)
                                        logger.info(f"Prodotto trovato e notificato: {product}")
                                    else:
                                        save_scan_result(product, "Trovato", "Non inviata", price, description, product_link, discount_reason)
                                        logger.info(f"Prodotto già notificato: {product}")
                                else:
                                    save_scan_result(product, "Trovato", "Non inviata", price, description, product_link, discount_reason)
                                    logger.info(f"Prodotto già scannerizzato recentemente: {product}")
                                found = True
                                break
                        if not found:
                            save_scan_result(product, "Non trovato", "Non inviata")
                            logger.info(f"Prodotto non trovato: {product}")
                    else:
                        save_scan_result(product, "Non trovato", "Non inviata")
                        logger.info(f"Prodotto non trovato: {product}")
                else:
                    save_scan_result(product, "Errore HTTP", "Non inviata")
                    logger.error(f"Errore HTTP durante la scansione del prodotto {product}: {response.status_code}")

            except Exception as e:
                save_scan_result(product, f"Errore: {str(e)}", "Non inviata")
                logger.error(f"Errore nella scansione del prodotto {product}: {str(e)}")

        logger.info(f"Attesa per il prossimo ciclo di scansione ({SCAN_INTERVAL} secondi)...")
        time.sleep(SCAN_INTERVAL)
# Funzione per avviare l'app
@app.route('/')
def home():
    return render_template('index.html')

# Funzione per visualizzare le statistiche
@app.route('/stats')
def stats():
    conn = sqlite3.connect(db_file)
    cursor = conn.cursor()
    cursor.execute("SELECT date, product, status, notification FROM scans ORDER BY date DESC")
    stats_data = [{'date': row[0], 'product': row[1], 'status': row[2], 'notification': row[3]} 
                  for row in cursor.fetchall()]
    conn.close()
    return render_template('stats.html', stats=stats_data)

# Funzione per aggiungere nuovi prodotti da monitorare
@app.route('/products', methods=['GET', 'POST'])
def products():
    if request.method == 'POST':
        product_name = request.form.get('product_name')
        if product_name:
            products_data = load_json(products_file)  # Carica i prodotti esistenti
            # Aggiungi il nome del prodotto direttamente alla lista
            products_data.append(product_name)
            save_json(products_file, products_data)  # Salva i prodotti aggiornati
            flash("Prodotto aggiunto con successo", 'success')
        else:
            flash("Il campo del prodotto è vuoto", 'error')
        return redirect(url_for('products'))

    # Carica i prodotti esistenti
    products_data = load_json(products_file)
    return render_template('products.html', products=products_data)

# Funzione per configurare i parametri (ripristinata la route /config)
@app.route('/config', methods=['GET', 'POST'])
def config():
    if request.method == 'POST':
        telegram_token = request.form.get('telegram_token')
        chat_id = request.form.get('chat_id')
        scan_interval = request.form.get('scan_interval')

        config_data = load_json(config_file)
        if telegram_token:
            config_data['telegram'] = {'token': telegram_token, 'chat_id': chat_id}
        if scan_interval.isdigit():
            config_data['scan_interval'] = int(scan_interval)
        
        save_json(config_file, config_data)
        flash("Configurazione aggiornata con successo", 'success')
        return redirect(url_for('config'))

    config_data = load_json(config_file)
    return render_template('config.html', config=config_data)

if __name__ == '__main__':
    # Avvia la scansione solo se il thread non è già in esecuzione
    scan_thread = threading.Thread(target=scan_ikea, daemon=True)
    scan_thread.start()

    # Avvia Flask senza reloader per evitare duplicazioni
    app.run(debug=True, use_reloader=False)
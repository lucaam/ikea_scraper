# Using the GUI

The admin GUI (port 8081) is in Italian, like the notifications. Every view
updates live while the scanner works (the pill in the top bar shows the
connection and the scanner state); a light, a dark and an automatic theme
are available, and the layout works on a phone.

## First steps

1. **Log in** with `ADMIN_TOKEN` (*Token amministratore*) or with your
   identity provider ([OAuth](oauth.md)).
2. **Negozi**: enable the stores to watch. The list comes from IKEA and is
   refreshed every `STORES_REFRESH_HOURS` (*Aggiorna elenco* refreshes it
   now); a store that disappeared from IKEA's list is flagged and keeps its
   setting.
3. **Prodotti**: add the products to watch (*Aggiungi un prodotto*).
4. **Notifiche**: add the Telegram chats and send a test message.
5. **Panoramica**: *Scansiona ora*, or wait for the next scan.

## Panoramica (overview)

Counters (watched products, available offers, new offers in the last 24
hours, notifications in the last 24 hours, enabled stores), the scanner state
(what it is searching right now, the next scheduled scan), a chart of the
last 30 days (new offers, offers gone, notifications), the latest offers, and
*Da sistemare*: what prevents notifications (no enabled store, no product, no
recipient, no Telegram token, scanner offline).

## Prodotti (watched products)

Each product has:

| Field | Meaning |
|---|---|
| *Nome del prodotto* | the query sent to IKEA's search, e.g. `BILLY` or `divano letto` |
| *Come riconoscere il prodotto* | **exact name** (the product name equals the query: the old behaviour), **all words** (every word of the query is in the name or the description) or **any result** (whatever IKEA's search returns) |
| *Prezzo massimo* | optional: more expensive offers are ignored |
| *Negozi* | all enabled stores, or a subset of them |
| *Prodotto attivo* | a disabled product is not searched |
| *Nota* | free text, shown only in the GUI |

The detail of a product shows its offers and the results of its last
searches. *Scansiona ora* on a product searches only that one.

!!! tip "Choosing the query"
    IKEA's search looks at the name and the description. A broad query in
    *any result* mode can return hundreds of offers: the search reads at most
    `IKEA_MAX_PAGES` pages and is then marked as *truncated* (nothing is
    marked as gone for it). Prefer *exact name* for product lines and *all
    words* for descriptions.

## Offerte (offers)

Every offer found by a watched product: photo, name and description, price
with the full price and the discount, condition, reason of the discount,
store, first and last time seen, and the products that matched it. Filters:
state (available, gone, all), store, watched product, text (name,
description or IKEA code), first seen since a date; sorting by date, price,
discount, name or store. *Esporta* downloads the filtered offers as CSV or
JSON.

The detail of an offer shows its price history and the notifications sent
for it, with the link to the offer on ikea.com.

An offer is **gone** (*non più disponibile*) when a complete search of a
product that matched it no longer lists it; it becomes available again if
IKEA lists it again.

## Scansioni (scans)

Every scan (scheduled, at startup or requested from the GUI) with its
duration, requests, matches, new offers, price drops, offers gone,
notifications and errors; the detail lists the result of each product search
(pages, results, matches, HTTP errors). A scan still waiting in the queue
can be cancelled.

## Notifiche (notifications)

- **Destinatari**: the Telegram chats that receive the messages. Add a chat
  id (a number, negative for groups and channels) or `@channelname`, with an
  optional label; disable or delete it, and send a test message. The chats of
  `TELEGRAM_CHAT_IDS` are listed as *Origine: ambiente* and can only be
  changed in the deployment.
- **Messaggi inviati**: every message sent or failed, with the error.

!!! note "Finding the chat id"
    A user must first start the bot (`/start`), a group must add it. Then
    open `https://api.telegram.org/bot<token>/getUpdates` and read
    `message.chat.id`, or forward a message to a bot such as @userinfobot.
    For a channel, add the bot as an administrator and use `@channelname` or
    the `-100...` id.

## Impostazioni (settings)

Scan interval (the default comes from `SCAN_INTERVAL_SECONDS`), pause of the
scheduled scans, notifications of new offers and of price drops, photo in the
messages. Each setting shows whether it is the default or was saved in the
GUI, and can be reset to the default. The changes apply from the next scan.

## Attività (activity)

The event log: scans, offers found and gone, price drops, notifications,
changes made in the GUI (with who made them), logins and the import of the
old data. It is kept `EVENTS_RETENTION_DAYS` days.

## Accessi (access)

- **Sessioni**: the active GUI sessions (token or OAuth, address, browser);
  revoke one or all the others.
- **Utenti**: e-mail addresses of OAuth users with their role (`admin` or
  `user`), for users who are not in an `OAUTH_ADMIN_GROUPS` group. The last
  administrator cannot be removed.

## Sistema (system)

Versions, scanner heartbeat and its configuration summary, database (path,
size, schema version, journal mode, row counts), the configuration warnings
of both processes and the recent requests to the scanner.

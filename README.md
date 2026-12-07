# Cruciverba Insieme (Parole-Crociate)

Un cruciverba italiano da giocare in due, in tempo reale, sulla stessa griglia:
un giocatore crea una stanza, condivide il codice di 4 lettere, l'altro entra
con il suo nome. Nessun account, nessuna password: il codice stanza è tutto
ciò che serve.

## Architettura

- `backend/` — API FastAPI (`server.py`). Le stanze vivono in memoria RAM
  (niente database): si azzerano a ogni riavvio e scadono dopo 2 ore di
  inattività. La generazione dello schema è asincrona: la creazione stanza
  risponde subito e il cruciverba arriva quando è pronto.
- `backend/italian_crossword.py` — risolutore: genera lo schema a caselle nere
  simmetrico e lo riempie con il dizionario italiano in `backend/data/`
  (parole per lunghezza, definizioni da WordNet italiano, livelli di difficoltà).
- `backend/crossword.py` — schema di riserva con un pool di parole difficili,
  usato solo se la generazione principale fallisce.
- `frontend/` — React (Create React App + craco): `Landing` (crea/entra) e
  `Game` (griglia condivisa, aggiornamento via polling dello stato stanza).
- Il giocatore riceve dal server un token opaco che il browser conserva e
  reinvia da solo: serve a non far scrivere estranei nelle caselle, ma è
  del tutto invisibile nell'interfaccia.

## Avvio in locale

Backend:

```sh
cd backend
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt   # runtime + test
uvicorn server:app --port 8000
```

Frontend:

```sh
cd frontend
yarn install   # oppure npm install
REACT_APP_BACKEND_URL=http://localhost:8000 yarn start
```

Test backend (unitari + API, nessun server da avviare):

```sh
cd backend
python -m pytest tests -q
```

## Variabili d'ambiente (backend)

Vedi `backend/.env.example`:

- `CORS_ORIGINS` — origini del frontend separate da virgola. Se non è
  impostata, è consentito solo `http://localhost:3000` (sviluppo locale).
  In produzione va impostata con l'indirizzo reale del frontend.
- `ROOM_TTL_SECONDS` — inattività dopo cui una stanza viene cancellata
  (default 7200, cioè 2 ore).
- `RATE_LIMIT_CREATE` / `RATE_LIMIT_JOIN` — creazioni/ingressi massimi
  per IP al minuto (default 10 / 20).

## Checklist di rilascio

1. `CORS_ORIGINS` impostata sull'indirizzo pubblico del frontend.
2. Test backend verdi (`pytest`) e build frontend riuscita.
3. Avvio a freddo: creare una stanza e misurare il tempo di generazione
   (atteso: pochi secondi; il log del server riporta per ogni schema
   difficoltà, tempo, numero di parole e definizioni duplicate — deve
   essere 0).
4. Due finestre sulla stessa stanza: una lettera scritta in una appare
   nell'altra entro ~1 secondo; "Nuovo cruciverba" aggiorna entrambe.
5. Dopo il rilascio, controllare i log di generazione per qualche giorno:
   tempi in crescita o duplicati > 0 segnalano un problema nei dati.

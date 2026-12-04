# THE New ASMA — Live Band PWA (v2.0)

> **Piattaforma Web Progressive (PWA) per la gestione collaborativa del repertorio, delle scalette e della performance live della band.**

Architettura **FastAPI + PWA Vanilla JS** con persistenza locale JSON/RAM e sincronizzazione cloud **Turso (libSQL)** e **GitHub Gist**.

---

## Funzionalità Principali del Sito

### 1. Autenticazione, Ruoli e Modalità Operative
- **Google OAuth2 + Whitelist Band**: accesso sicuro con cookie di sessione firmato (`HttpOnly`), pseudonimi automatici dei musicisti e distinzione tra ruolo **Amministratore** e **Band Member**.
- **Modalità Casa / Palco (Semplificata)**: navigazione protetta per studio e palco live senza rischio di modifiche accidentali al database (trasposizione al volo temporanea sul palco, consultazione scalette in sola lettura, generazione PDF).
- **Modalità Editing Completo**: creazione/modifica brani e scalette, salvataggio permanente della tonalità, gestione repertori personali e promozione.

### 2. Repertori, Brani e Motore Musicale AML
- **Repertori Ufficiali e Personali**: isolamento tra il *Repertorio Ufficiale* della band (gestibile solo da Admin) e i repertori personali di ogni musicista, con possibilità di **Fork Personale** e **Promozione a Ufficiale**.
- **ASMA Markup Language (AML)**: formato testuale compatibile con ChordPro ed esteso per griglie ritmiche (`| DO | SOL |`), sezioni (`[INTRO]`, `[STROFA]`, `[RITORNELLO]`, `[SPECIALE]`, `[OUTRO]`), note/commenti, preset tastiera (`{scena: ...}`), stacchi (`{stacco: ...}`), interruzioni di colonna (`{colb}`) e salti pagina (`{np}`).
- **Motore Deterministico (`asma_core/music_engine.py`)**: trasposizione istantanea `[-12, +12]` client-side e server-side, conversione notazione **Italiana (`DO RE MI`) / Internazionale (`C D E`)**, riconoscimento automatico tonalità e circolo delle quinte.
- **Gestione Medley Avanzata**: inserimento guidato di spezzoni Medley (titolo, artista, tonalità) e **Impaginatore Medley Device-Aware** con anteprima reale delle pagine sul dispositivo scelto.

### 3. Importazione Multi-Sorgente e Verifica Completezza
- **Ricerca Web & Import da URL**: ricerca accordi e importazione da portali web (Accordi e Spartiti, Ultimate-Guitar, Skitarrate) con badge qualità.
- **Incolla Testo/Accordi**: conversione automatica da testi tradizionali con accordi sopra le parole al formato AML.
- **Vision AI Multipagina**: digitalizzazione automatica di spartiti cartacei tramite fotocamera o upload multi-pagina (`POST /api/songs/import-vision`).
- **Analisi Completezza (LRCLIB) & Completamento AI**: verifica automatica di strofe/ritornelli mancanti, completamento assistito con Google Gemini AI e **UNDO / Ripristino** dell'originale; strumenti batch di audit e finalizzazione riservati all'Admin.

### 4. Modalità Palco Live (60 fps) & Offline PWA
- **Vista Palco Dedicata**: rendering ad alto contrasto personalizzabile (colori testo/accordi/tag separati per palco), scorrimento automatico fluido, controllo velocità, trasposizione temporanea istantanea e navigazione tra i brani della scaletta.
- **Supporto Hardware Live**: supporto pedaliere Bluetooth HID (AirTurn/PageFlip), metronomo Web Audio e blocco standby schermo (*Wake Lock*).
- **Resilienza Offline (Service Worker + Snapshot)**: caching locale automatico di repertori, brani, scalette, profili dispositivo e anteprime PDF per continuità di servizio anche senza rete sul palco.

### 5. Impaginazione PDF Device-Aware, Stampa ed Esportazione
- **Profili Dispositivo e Preferenze Cloud**: configurazione per singolo musicista e per dispositivo (*Huawei MediaPad M5*, *Huawei MatePad*, *iPad 10.2"*, *Samsung Galaxy Tab*, *Pixel 8 Pro*, *Foglio A4*) con font, colonne (`1` o `2`), margini e colori salvati su Turso Cloud DB.
- **PDF Engine (`asma_core/pdf_engine.py`)**: generazione PDF ReportLab calibrata sulle dimensioni fisiche del dispositivo o in formato **A4 stampabile** (singolo brano, elenco repertorio e fascicolo scaletta consolidato), con anteprima paginata e modale di esportazione mobile/stampa.
- **Esportazione Multi-App**: export diretto verso **MobileSheets**, **SongBookPro**, **OnSong**, **ChordPro** e archivi offline.

### 6. Amministrazione, Monitoraggio e Simulatore
- **Audit Log & Analytics (Admin)**: registro operazioni e utilizzo musicisti con esportazione dedicata.
- **Backup & Restore (Admin)**: esportazione/ripristino completo del database dell'applicazione.
- **Manuale Ufficiale & Changelog**: manuale utente generabile anche in PDF autocompilato e registro versioni integrato.
- **Simulatore Dispositivi (`/simulatore`, solo Admin)**: ambiente di test per verificare layout, breakpoint (es. 1 vs 2 colonne), barra browser vs PWA e comportamento mobile/PDF su tablet e smartphone reali della band (`simulatore.html`).

---

## Architettura del Progetto

- [`api_server.py`](api_server.py): Backend REST FastAPI, autenticazione Google OAuth2, servizio statico PWA e endpoint `/api/*`.
- [`frontend/`](frontend/): Client PWA (`index.html`, `app.js`, `style.css`, `sw.js`, `manifest.json`).
- [`simulatore.html`](simulatore.html): Simulatore viewport dispositivi della band (protetto lato server per soli Admin su `/simulatore`).
- [`asma_core/`](asma_core/): Moduli core Python:
  - [`models.py`](asma_core/models.py): Modelli di dominio (`Song`, `Repertoire`, `Setlist`, `Revision`, `DeviceProfile`, `AuditEntry`).
  - [`music_engine.py`](asma_core/music_engine.py): Motore musicale deterministico (Pitch Class, trasposizione, notazione ITA/INT, rilevamento tonalità).
  - [`aml_parser.py`](asma_core/aml_parser.py): Parser AST AML e serializzatore bidirezionale.
  - [`pdf_engine.py`](asma_core/pdf_engine.py): Generazione PDF ReportLab device-aware e A4.
  - [`storage_manager.py`](asma_core/storage_manager.py): Storage locale JSON + indice SQLite in RAM + cestino.
  - [`turso_client.py`](asma_core/turso_client.py) & [`gist_client.py`](asma_core/gist_client.py): Sincronizzazione persistente cloud.
  - [`auth_manager.py`](asma_core/auth_manager.py), [`preferences_manager.py`](asma_core/preferences_manager.py), [`device_manager.py`](asma_core/device_manager.py), [`audit_logger.py`](asma_core/audit_logger.py).
  - [`web_importer.py`](asma_core/web_importer.py), [`import_engine.py`](asma_core/import_engine.py), [`export_engine.py`](asma_core/export_engine.py), [`completeness_checker.py`](asma_core/completeness_checker.py), [`ai_service.py`](asma_core/ai_service.py), [`manual_engine.py`](asma_core/manual_engine.py).
- [`tests/`](tests/): Suite di test automatici `unittest`.

---

## Avvio Rapido in Locale

### 1. Requisiti
- Python 3.10+
- Dipendenze in [`requirements.txt`](requirements.txt) (`fastapi`, `uvicorn`, `reportlab`, `pymupdf`, `beautifulsoup4`, `libsql-client`, `Authlib`, `httpx`, `requests`, `toml`)

### 2. Installazione
```powershell
pip install -r requirements.txt
```

### 3. Configurazione Credenziali
Copia [`config/secrets.toml.example`](config/secrets.toml.example) in `config/secrets.toml` (ignorato da Git) oppure imposta le variabili d'ambiente (`GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN`, `GEMINI_API_KEY`).

### 4. Avvio Server
```powershell
uvicorn api_server:app --host 0.0.0.0 --port 8000
```
L'applicazione sarà disponibile su `http://localhost:8000/`.

### 5. Esecuzione Test Automatici
```powershell
python -m unittest discover tests
```

---

## Health Check & Deploy
- Endpoint di monitoraggio: `GET /api/health` (restituisce HTTP 200 JSON con stato applicazione e conteggi archivio).
- Configurazione deploy Render inclusa in [`render.yaml`](render.yaml) e [`Procfile`](Procfile).

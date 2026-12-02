# Traduzione in italiano e nuova Home — design

Stato: design; fase 0 fatta (2 dicembre 2026), fasi 1–5 da fare. 1 dicembre 2026. Sostituisce la proposta
`docs/plans/traduzione-in-italiano.md` (ricerca, fonti e tabella dei modelli restano lì).

## Perché

Il caso più frequente dell'utente: **un video in un'altra lingua (di solito inglese) da
sottotitolare in italiano**. Oggi l'app trascrive solo nella lingua del parlato. Whisper
traduce solo verso l'inglese, quindi serve un passo di traduzione a parte.

Che cosa conta, in ordine:
1. **Tempi dei sottotitoli giusti.**
2. **Buona qualità della traduzione**, anche sui dialoghi dei film.
3. **Tutto sul computer**: niente cloud. Internet serve al massimo una volta, per scaricare
   il modello. Dopo l'app funziona offline.
4. **Chi apre l'app per la prima volta capisce la Home** senza spiegazioni.

## Obiettivi

- Video in lingua X, sottotitoli in italiano, con **un solo clic** su "Avvia trascrizione".
- Se la lingua del video e quella dei sottotitoli coincidono, **si trascrive e basta**. Nessuna
  traduzione, nessun modello in più. Vale anche con "Automatica", quando Whisper rileva
  l'italiano.
- I tempi vengono dalla trascrizione nella lingua originale. La traduzione **non li cambia mai**.
- La traduzione è un passo a sé, che **riparte da dove era arrivata** dopo un crash o un
  annullamento.
- Nell'editor, nei progetti tradotti, il tasto **"Mostra originale"** affianca il testo
  originale a quello italiano.
- I progetti esistenti e gli SRT importati si possono tradurre dall'editor ("Traduci in
  italiano").

## Non obiettivi (per ora)

- Lingue di arrivo diverse dall'italiano. Il codice però non deve dare per scontato
  l'italiano: la lingua di arrivo è un parametro.
- Video in più lingue mescolate.
- Traduzione direttamente dall'audio (speech translation): si perderebbero i tempi delle
  parole e l'originale da rivedere.
- Traduzione in cloud. Potrà diventare un altro motore dietro la stessa interfaccia.
- Esportare l'originale e la traduzione nello stesso file.

## Anti-obiettivi (sarebbe un fallimento anche se funzionasse)

- La Home si riempie di spiegazioni, frecce e opzioni nuove a vista.
- La traduzione sposta i tempi o fonde e divide i sottotitoli.
- La traduzione blocca la trascrizione: se manca il modello o la libreria, o se si annulla,
  si ottiene comunque il progetto trascritto.
- Serve una connessione a ogni uso.
- Il modello di traduzione viene scaricato senza conferma, o allo splash.

## Vincoli

- Mac dell'utente: M1 con **8 GB di RAM** e circa **6 GB liberi** su disco. Whisper large-v3
  e il traduttore **non stanno in memoria insieme**.
- L'app è cross-platform: macOS ARM e Intel, Windows. CI su Linux, macOS e Windows **senza**
  i motori di inferenza.
- Regole di `CLAUDE.md`:
  - `core/` non importa da `ui/`;
  - niente `sys.platform` fuori da `platform_support.py`;
  - niente `print`, colori dai token del tema;
  - ogni modifica ai sottotitoli passa dal `QUndoStack`;
  - docstring e commenti in italiano.
- Come per la diarizzazione, la dipendenza nuova è **facoltativa e mai bloccante**.

## Approcci considerati

1. **Gemma su llama.cpp** (`llama-cpp-python`, modello GGUF a 4 bit) — **scelto
   dall'utente**.
   - Traduce 20–30 sottotitoli alla volta, con il contesto delle righe già tradotte e il
     glossario, e può accorciare una riga entro un numero di caratteri.
   - Contro: una libreria nuova da compilare e includere nel build, circa 2,5–3 GB di
     modello, ed è più lento.
2. **NLLB-200 su CTranslate2.** CTranslate2 c'è già e il modello è più piccolo, ma traduce
   una frase alla volta: niente contesto, niente righe accorciate, debole sui dialoghi.
   Scartato come motore principale. L'interfaccia del motore lo lascia aggiungere più avanti.
3. **Traduzione nella Home come sezione separata** ("Traduzione" tra Editor ed Esportazione).
   Scartata dall'utente: due passi a mano nel caso più comune. Si è scelto tutto nella Home.

**Modello (deciso dalla fase 0, 2 dicembre):** **Gemma 4 E4B-it Q4_0**
(`ggml-org/gemma-4-E4B-it-GGUF`, file `gemma-4-E4B-it-Q4_0.gguf`, 4,59 GB, Apache 2.0),
con il prompt "via di mezzo" scelto dall'utente. Misure e testo del prompt in
`docs/plans/traduzione-fase0-risultati.md`. Gemma 4 è uscito dopo questo design: rispetto a
Gemma 3 4B ha chrF 48,98 contro 45,0 ed è quasi due volte più veloce (1,7 s per
sottotitolo). Il 12B non entra in 8 GB; si potrà proporre più avanti a chi ha almeno 16 GB,
come fa `whisper_models.recommended_model`.

## Home (approvata con una bozza visiva)

Ordine della colonna Impostazioni:

1. **Lingua del video** | **Lingua dei sottotitoli**: due tendine affiancate, con le sole
   etichette. Niente frecce e niente frasi di spiegazione.
   - Video: Automatica (predefinita per i nuovi utenti), Italiano, Inglese, Spagnolo, Francese,
     Tedesco. Sono le lingue di oggi; "Rilevamento automatico", che oggi è in fondo, sale in
     testa con il nome "Automatica".
   - Sottotitoli: Italiano (predefinito) e "Come il video".
   - Le due scelte si ricordano tra un avvio e l'altro (QSettings, come le altre preferenze
     della Home).
   - **Aggiornamento** (*mia scelta*): chi ha già delle preferenze salvate tiene la sua lingua
     del video, quindi chi aveva Italiano resta su Italiano. "Lingua dei sottotitoli" parte da
     Italiano. Il risultato non cambia rispetto a oggi: video in italiano, sottotitoli in
     italiano, nessuna traduzione.
   - **Automatica senza perdere qualità sull'italiano** (*mia scelta*, da confermare con il
     benchmark): oggi con "Automatica" Whisper parte senza il prompt iniziale italiano
     (`prompt_for(None)`), quindi sugli italiani rende un po' meno. Il motore prima rileva la
     lingua (faster-whisper lo fa già sui primi 30 s), poi decodifica con il prompt di quella
     lingua, come se fosse stata scelta a mano. È un cambiamento al motore: va misurato con
     `tools/benchmark.py` su FLEURS italiano, "Italiano" contro "Automatica", e deve dare lo
     stesso testo.
2. **Formato sottotitoli**: FILM ⓘ / REEL ⓘ, più Dinamico solo con REEL. Come oggi.
3. **Persone che parlano**, con la riga "più veloce / più lento". Come oggi.
4. **▸ Altre impostazioni**, chiuso di default. Dentro: modello Whisper, glossario, filtro
   VAD, cioè le righe di oggi così come sono. Lo stato aperto o chiuso si ricorda.
5. Pulsante **"Avvia trascrizione"**. Il testo non cambia. Se le lingue sono diverse, la
   traduzione parte da sola dopo la trascrizione.

**Stima del tempo** (già nella Home): con lingue diverse si aggiunge la traduzione, stimata
dalla velocità misurata come già si fa per Whisper (`progress/translate_secs_per_cue/<modello>`
in QSettings; finché manca una misura, si usa un valore di partenza della fase 0).

**Configurazione `.vsrtconfig`:** campo nuovo `target_language` (`"it"` oppure `""` per
"come il video"). Un file `.vsrtconfig` vecchio importato, senza il campo, vale `""` e si
comporta come oggi. Le preferenze della Home seguono la regola di aggiornamento qui sopra.

**Altezza minima:** la Home non deve diventare più alta di oggi. Il riquadro chiuso libera più
spazio di quanto ne prendano le due tendine (`MainWindow._fit_min_height`,
`_SettingsRows.refresh_min_height`).

## Il flusso

```
Avvia ─▶ Trascrizione (come oggi, nella lingua del video)
           │
           ├─ lingua rilevata/scelta == lingua sottotitoli ─▶ fine (come oggi)
           │
           └─ diverse ─▶ salva subito l'autosave (progetto trascritto)
                          ─▶ libera Whisper dalla memoria
                          ─▶ modello di traduzione presente? ──no──▶ chiedi il download
                          ─▶ Traduzione a blocchi (schermata di avanzamento)
                          ─▶ progetto tradotto ─▶ Risultato / Editor
```

- **Lingua rilevata:** il motore la conosce già (`info.language`), ma oggi non arriva alla UI.
  Il worker emette un segnale `language(str)`, oppure la restituisce con i segmenti. Con
  "Automatica" la decisione "traduco o no" si prende dopo la trascrizione, con la lingua
  rilevata.
- **Schermata di avanzamento:** una seconda fase, "Traduzione in italiano", con lo stesso
  timer, la percentuale (sottotitoli tradotti sul totale) e il log delle righe tradotte, come
  oggi per le frasi trascritte. Il riepilogo diventa per esempio
  `large-v3 · Film · 2 voci · VAD attivo · en → it`.
- **Annulla durante la traduzione:** il progetto si apre **trascritto e non tradotto**. Il
  lavoro già fatto resta nella cache (vedi sotto) e "Traduci in italiano" nell'editor
  riprende da lì.
- **Modello mancante** (*mia scelta*: la domanda arriva prima di avviare, non a metà, perché
  su un video lungo l'utente può essersi allontanato):
  - la conferma si chiede **al clic su "Avvia"**, nella stessa finestra di
    `ProjectWidget._confirm_model_download` per Whisper, con nome, provenienza e dimensione.
    Con lingue scelte e diverse la frase è "serve il modello di traduzione"; con "Automatica"
    è "se il video non è in italiano serve il modello di traduzione";
  - il download parte solo se serve davvero, cioè dopo la trascrizione e con la lingua
    rilevata diversa;
  - in alternativa si può **scegliere un file `.gguf` già scaricato**, per i computer offline;
  - se l'utente rifiuta, o se è offline e il modello non c'è, il progetto si apre trascritto,
    con un avviso.
- **`llama-cpp-python` assente:** il progetto si apre trascritto. "Lingua dei sottotitoli"
  resta utilizzabile; la Home avvisa con la stessa logica della riga "non disponibile: …"
  delle voci.

## Il modulo di traduzione (`core/translation.py`)

Indipendente dalla UI e testabile con un motore finto.

**Interfaccia del motore** (`Translator`): riceve un blocco di voci numerate, più il contesto
(righe precedenti già tradotte, glossario, voci di chi parla, limite di caratteri per voce) e
restituisce le righe tradotte. Implementazioni:
- `LlamaTranslator`: llama.cpp. Carica il GGUF con tutti i layer sulla GPU dove c'è (Metal o
  CUDA), altrimenti CPU. Contesto di circa 4k token, temperatura 0.
- `FakeTranslator` nei test. Nessun test di CI usa un modello vero.

**Unità di traduzione = un sottotitolo del template.** La trascrizione nella lingua originale,
con le regole FILM/REEL e i tagli a ogni cambio di voce (`core.subtitle_layout`), dà i
sottotitoli con i loro tempi. Ogni sottotitolo tradotto **eredita inizio e fine del suo
originale**.

Eccezioni:
- **Dialoghi** (`"- …\n- …"`, due voci): ogni riga va al modello come voce a sé, con la sua
  persona. Si ricompongono con trattino e a capo, come oggi.
- **Reel e Reel Dinamico** (*deciso dopo la fase 0, scelta lasciata a me dall'utente*):
  tradotti un sottotitolo alla volta, i pezzi di frase danno un italiano a pezzi ("i lenti
  canali / di comunicazione / stili nell'Occidente").
  - L'unità da tradurre è la **frase**: sottotitoli consecutivi uniti fino alla fine della
    frase (punteggiatura, pausa o cambio di voce).
  - Il testo italiano si ridivide con l'impaginazione dell'app (`core.subtitle_layout`,
    regole REEL o Dinamico) **dentro l'intervallo di tempo della frase**, con i tempi delle
    parole stimati in proporzione ai caratteri.
  - Inizio e fine di ogni frase restano quelli dell'audio; dentro la frase i tagli si
    spostano un poco. Solo per i reel cade la regola "ogni sottotitolo eredita i tempi del
    suo originale"; nei film resta.

**Ciclo per blocco** (20–30 voci; la dimensione esatta la fissa la fase 0):
1. Prompt con le voci numerate e, per ognuna, il **massimo di caratteri**: il minimo tra
   (righe del formato × caratteri per riga) e (durata × caratteri al secondo massimi), dai
   limiti di `ReadabilityLimits` del progetto. Poi le ultime ~10 righe già tradotte come
   contesto, il glossario e "Persona N:" davanti alle battute.
   - **Glossario** (*mia scelta*): è lo stesso elenco di oggi (`DecodingOptions.glossary`).
     Al traduttore arriva come "termini da lasciare così come sono" (nomi, marchi, termini
     tecnici). Niente coppie termine → traduzione e niente campo nuovo nella Home.
2. **Controllo del numero di righe.** Se non tornano, si ritenta con il blocco diviso a metà,
   e così via fino a una voce sola con le vicine come contesto.
3. **Controllo della lunghezza.** Ogni riga troppo lunga si richiede **una volta**, da sola,
   chiedendo di condensare. Se sfora ancora, si tiene e si segnala nell'editor (vedi sotto).
4. L'a capo lo fa il codice che c'è già, che rispetta gli a capo dei dialoghi.

**Che cosa cambia in `Subtitle`:**
- campo nuovo `source_text` (il testo originale). Vuoto = sottotitolo non tradotto;
- nella traduzione:
  - `text` = italiano;
  - `asr_text`, `uncertain` e `words` della trascrizione originale restano accessibili per
    l'originale (servono a "Mostra originale" e alle parole incerte dell'originale), ma **non**
    devono valere per il testo italiano;
  - le parole del reel si stimano in proporzione: `word_timing.word_spans` lo fa già senza
    `words`, mentre con `words` di uguale numero di token prenderebbe i tempi inglesi uno a uno,
    che è sbagliato.
  - *Proposta:* campi `source_text`, `source_words`, `source_uncertain`, con `asr_text`,
    `uncertain` e `words` vuoti dopo la traduzione. Il builder può scegliere un'altra forma, se
    rispetta queste regole.
- Dividi e unisci (`undo_commands`) trattano `source_text` come oggi `asr_text`: unendo si
  concatena, dividendo si tiene per intero sulla prima metà oppure si divide in proporzione.
  *Mia scelta: per intero sulla prima metà, la seconda vuota*; meno sorprese di una divisione a
  metà frase.

**`SubtitleProject` e `.v2srt`:** campi facoltativi `source_language` (es. `"en"`),
`target_language` (`"it"`) e `translation_model` (nome del modello). Come per
`subtitle_format`, i file vecchi li leggono vuoti. L'etichetta del progetto nell'editor
aggiunge `en → it`.

## Ripresa dopo crash o annullamento

- Appena finita la trascrizione si scrive **subito** l'autosave, senza aspettare il timer di
  2 minuti: un crash durante la traduzione non perde la trascrizione.
- Ogni blocco tradotto finisce in una **cache su disco** in `platform_support.app_cache_dir()`
  (`translations/<chiave>.json`). La chiave è fatta da modello, lingua di arrivo e hash del
  testo originale di ogni voce. Riprendere significa ritradurre solo le voci senza voce in
  cache. È sicuro anche se nel frattempo l'originale è stato modificato: le voci cambiate
  hanno un altro hash.
- Dopo un crash il ripristino dell'autosave (che c'è già) riapre il progetto trascritto.
  "Traduci in italiano" riparte quasi subito dalla cache.
- La cache si pulisce con regole semplici: file più vecchi di 30 giorni. *Mia scelta.*

## Editor

- **"Mostra originale":** un interruttore nella barra della timeline, visibile solo se il
  progetto ha almeno un `source_text`. Acceso, aggiunge alla tabella una colonna "Originale"
  in sola lettura accanto al testo. Lo stato si ricorda.
- **"Traduci in italiano":** nel menu dell'editor, per progetti trascritti in un'altra lingua
  o per SRT importati.
  - Per gli SRT importati, dove la lingua non si sa, una piccola finestra chiede la lingua
    dell'originale (predefinita "Automatica": decide il modello).
  - Mentre traduce, l'editor è bloccato come durante la trascrizione, con la stessa schermata
    di avanzamento.
  - Il risultato entra come **un solo comando di annullamento** ("Traduci in italiano").
- **Righe troppo lunghe:** contano già come problema di caratteri al secondo e di lunghezza
  (`subtitle_table_model`, issues). Non serve un segnale nuovo, a meno che la fase 0 non mostri
  un bisogno.

## Memoria, disco, download

- Prima di caricare il traduttore si libera Whisper (`engine._model_cache` più `gc.collect()`,
  che c'è già). Dopo la traduzione il traduttore si libera a sua volta.
- **Il modello:**
  - si scarica nella cache di Hugging Face, come Whisper, oppure si sceglie un file `.gguf`;
  - non si scarica mai allo splash;
  - prima del download si controlla lo spazio libero e si avvisa se non basta;
  - la sorgente esatta (repository e file, licenza Gemma, eventuale accesso riservato del
    repository ufficiale) si fissa nella fase 0.
- **Build:**
  - `llama-cpp-python` va in `app/requirements.txt` come dipendenza facoltativa, come
    sherpa-onnx; con Metal su macOS ARM, CPU su Intel e Windows;
  - PyInstaller deve includere la libreria nativa;
  - `--self-test` ne controlla il caricamento;
  - il modello **non** è incluso nell'app (pesa troppo), come le voci di Whisper oltre quella
    inclusa con `--with-model`.

## Fasi

0. **Prova sul campo.** Ogni download si fa solo dopo un sì esplicito dell'utente, con nome,
   fonte e dimensione.
   - `tools/traduzione_prova.py` confronta TranslateGemma 4B e Gemma 3 4B-it (GGUF Q4_K_M).
   - Clip FLEURS inglesi con il riferimento italiano (`tools/prepara_fleurs.py`), più una scena
     di film giudicata a orecchio.
   - Misure: chrF (sacrebleu), percentuale di blocchi con il numero di righe giusto, righe
     entro il limite di caratteri, sottotitoli al secondo e memoria di picco sull'M1 da 8 GB.
   - Prova anche il Dinamico (sezione sopra).
   - Esce con: il modello scelto, la dimensione del blocco, la velocità di partenza per la
     stima e la sorgente del download.
   - Chi la esegue: questa sessione, sul Mac dell'utente (circa 10 GB liberi a dicembre
     2026). I due modelli ci stanno insieme; finita la prova si cancella quello scartato.
   - Le fasi 1–5 partono dopo, con i valori misurati: niente numeri provvisori.
1. **Nucleo:** `core/translation.py` (interfaccia, blocchi, controlli, cache), i campi nuovi in
   `Subtitle`, `SubtitleProject` e `.v2srt`, dividi/unisci. Test con `FakeTranslator`.
2. **Home e flusso:**
   - le due tendine e "Altre impostazioni";
   - `target_language` nel `.vsrtconfig`;
   - la lingua rilevata che arriva alla UI e la fase di traduzione nell'avanzamento;
   - il download con conferma o il file `.gguf`, l'annulla, l'autosave immediato;
   - la stima.
3. **Editor:** "Mostra originale", "Traduci in italiano" (anche per gli SRT importati),
   l'etichetta `en → it`.
4. **Reel:** evidenziazione stimata e Dinamico tradotto.
5. **Build:** requisiti, PyInstaller (mac e Windows), self-test, `CLAUDE.md`.

## Lasciato al builder

- Forma esatta del prompt e del formato delle righe numerate, che dipende dal modello scelto in
  fase 0.
- Dove vive il segnale della lingua rilevata (segnale a parte o dato insieme ai segmenti).
- Disposizione della colonna "Originale" (larghezze, a capo).
- Nomi di classi e file, purché rispettino le regole di `CLAUDE.md`.

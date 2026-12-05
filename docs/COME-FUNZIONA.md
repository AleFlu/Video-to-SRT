# Come funziona Video → SRT

Una guida completa all'app: cosa vede chi la usa, cosa succede dentro quando si trascrive e si
traduce, dove finiscono i file e come è organizzato il codice. Per le regole di sviluppo e le
trappole note c'è [`CLAUDE.md`](../CLAUDE.md); per installarla, il [README](../README.md).

**Indice**

1. [In breve](#1-in-breve)
2. [Il percorso di un video](#2-il-percorso-di-un-video)
3. [Dentro la trascrizione](#3-dentro-la-trascrizione)
4. [Chi parla](#4-chi-parla)
5. [Come si formano i sottotitoli](#5-come-si-formano-i-sottotitoli)
6. [La traduzione](#6-la-traduzione)
7. [L'editor](#7-leditor)
8. [L'esportazione](#8-lesportazione)
9. [Il progetto, i salvataggi e l'annullamento](#9-il-progetto-i-salvataggi-e-lannullamento)
10. [Più progetti, più copie dell'app e la memoria](#10-più-progetti-più-copie-dellapp-e-la-memoria)
11. [I modelli e dove stanno le cose](#11-i-modelli-e-dove-stanno-le-cose)
12. [Il codice](#12-il-codice)
13. [Test, CI e build](#13-test-ci-e-build)
14. [Strumenti di misura](#14-strumenti-di-misura)
15. [Limiti noti](#15-limiti-noti)

---

## 1. In breve

Video → SRT prende un video o un audio e produce **sottotitoli italiani**:

- se si parla italiano, li **trascrive** con Whisper;
- se si parla inglese, spagnolo, francese o tedesco, prima trascrive nella lingua del video e poi
  **traduce** in italiano con Gemma 4;
- i sottotitoli escono già impaginati per la lettura (**film** o **reel**), si rivedono
  nell'**editor** e si esportano come file (`.srt`, `.vtt`, `.txt`, `.ass`, progetto `.v2srt`)
  o come **video MP4 con i sottotitoli impressi**.

Tutto gira sul computer: niente cloud, niente account. Internet serve solo la prima volta, per
scaricare i modelli.

```mermaid
flowchart LR
    A[Video o audio] --> B[Trascrizione<br/>Whisper]
    B --> C{Lingua del video<br/>= italiano?}
    C -- sì --> E[Sottotitoli]
    C -- no --> D[Traduzione<br/>Gemma 4]
    D --> E
    E --> F[Editor]
    F --> G[SRT · VTT · TXT · ASS · .v2srt]
    F --> H[MP4 con sottotitoli]
```

---

## 2. Il percorso di un video

L'app ha una finestra con **progetti in schede** (come un browser). Ogni progetto ha tre tab:
**Trascrizione**, **Editor**, **Esportazione**.

### Home

È la tab Trascrizione prima di cominciare. A sinistra la **zona di rilascio** (si trascina il
file o si clicca) e i **recenti**; a destra le **impostazioni**:

| Impostazione | Cosa decide |
|---|---|
| **Lingua del video** | Automatica, Italiano, Inglese, Spagnolo, Francese, Tedesco |
| **Lingua dei sottotitoli** | Italiano (traduce se serve) o "Come il video" (solo trascrizione) |
| **Formato** | FILM o REEL; con REEL compare l'interruttore **Dinamico** |
| **Persone che parlano** | Una sola, oppure "Riconosci da sola" / un numero preciso di voci |
| **Modello** | quale Whisper usare; il consigliato per questo computer è segnato |
| **Altre impostazioni** | glossario, prompt, filtro voce (VAD), limiti di leggibilità |

Il pulsante **Avvia** stima anche quanto ci vorrà, in base alla velocità misurata sulle
trascrizioni precedenti.

Le impostazioni si possono salvare e condividere come **profilo** `.vsrtconfig`
(*File → Importa / Esporta configurazione*).

### Avanzamento

Mostra le fasi (pre-elaborazione audio, caricamento del modello, trascrizione, segmentazione,
ottimizzazione dei tempi e, se serve, traduzione), la percentuale, il tempo trascorso e quello
che manca. Nel log compare ogni frase appena trascritta o tradotta. **Interrompi** chiede
conferma: una trascrizione interrotta si perde, una traduzione interrotta apre il progetto
trascritto e tiene le righe già tradotte per la volta dopo.

### Risultato

Un riepilogo (quanti sottotitoli, statistiche) e un'anteprima in sola lettura. Se la traduzione
non è stata fatta o non è riuscita, il motivo è scritto qui sopra l'anteprima. Da qui si va
all'**Editor** o all'**Esportazione**.

### Editor e Esportazione

Vedi le sezioni [7](#7-leditor) e [8](#8-lesportazione).

---

## 3. Dentro la trascrizione

Il lavoro pesante sta in `app/engine.py` e gira in un thread a parte
(`core/transcription_worker.py`), così l'interfaccia resta reattiva.

```mermaid
flowchart TD
    A[File] --> B[FFmpeg: audio mono 16 kHz]
    B --> C[Riduzione rumore<br/>highpass · afftdn · loudnorm]
    C --> D[Silero VAD: dove c'è voce]
    D --> E[Rilevamento della lingua<br/>sul parlato, in più punti]
    E --> F[faster-whisper<br/>beam search, prompt, glossario]
    F --> G[Parole con inizio, fine, probabilità]
    G --> H[Recupero del parlato saltato]
    H --> I[Chi parla<br/>facoltativo]
    I --> J[Impaginazione in sottotitoli]
```

**Passo per passo**

1. **Audio.** FFmpeg estrae l'audio a 16 kHz. Con la riduzione del rumore attiva toglie i bassi
   (`highpass` 80 Hz), il fruscio (`afftdn`) e livella il volume (`loudnorm`). Se la
   pre-elaborazione fallisce si usa l'audio originale.
2. **Filtro voce (VAD).** Silero VAD segna i tratti con voce; Whisper non riceve i silenzi e la
   musica, e così inventa meno frasi.
3. **Lingua.** In "Automatica" la lingua si riconosce ascoltando il parlato trovato dal VAD in
   più punti del video, non l'inizio del file (sigle e musica ingannavano Whisper). Se due punti
   sicuri danno lingue diverse, il video è in più lingue e Whisper lavora in modalità
   multilingue.
4. **Whisper.** faster-whisper (CTranslate2) decodifica con beam search (5), temperature di
   ripiego e un **prompt iniziale** scritto come un esempio di trascrizione ben fatta: Whisper
   non segue istruzioni, imita lo stile del testo che lo precede. Il **glossario** aggiunge nomi,
   marchi e termini inglesi da scrivere così come sono; arriva a Whisper come una breve frase
   nella lingua del video, perché una frase in un'altra lingua finiva copiata nei sottotitoli.
   Ogni parola esce con inizio, fine e probabilità.
5. **Parlato saltato.** Se il VAD dice "qui c'è voce" ma Whisper non ha scritto nulla, quel
   tratto viene ritrascritto da solo; le parole "stirate" su molti secondi vengono sostituite.
6. **Parole incerte.** Le parole con probabilità sotto 0,5 restano segnate e l'editor le
   evidenzia.

L'avanzamento di Whisper arriva a blocchi di 30 secondi: per non lasciare la barra ferma,
l'app la fa salire con la velocità attesa (misurata sulle trascrizioni precedenti e salvata
per ogni modello), senza mai superare il 90 % né tornare indietro.

---

## 4. Chi parla

Facoltativo, in `core/diarization.py`, con **sherpa-onnx** e due modelli piccoli (segmentazione
pyannote 3.0 e impronta della voce 3D-Speaker, circa 40 MB in tutto).

- Si analizza l'audio **originale** (non quello ripulito per Whisper) e si trovano i turni di
  ciascuna voce.
- Ogni parola prende la voce del turno con cui si sovrappone di più.
- L'impaginazione va a capo a ogni cambio di voce.
- Nei film due battute brevi e complete diventano un **dialogo** su due righe (`- …` / `- …`,
  come nella guida Netflix); nei reel mai.
- Nell'editor si dà un nome a ogni voce ("Persona 1" → "Nico"); i nomi restano nel `.v2srt`.

Costa circa 10 secondi in più per ogni minuto di audio. Senza sherpa-onnx o senza i modelli
l'app trascrive lo stesso e la Home dice perché la funzione non è disponibile.

---

## 5. Come si formano i sottotitoli

`core/subtitle_layout.py` trasforma le parole con i tempi in sottotitoli, seguendo regole di
leggibilità professionali.

| Formato | Righe | Caratteri per riga | Durata massima | Note |
|---|---|---|---|---|
| **Film** | 2 | 42 | 7 s | punteggiatura completa |
| **Reel** | 1 | 32 | 4 s | niente punto o virgola in fondo |
| **Dinamico** | 1 | 24 | 2,5 s | al massimo 3 parole |

Regole comuni:

- **velocità di lettura**: l'obiettivo è 17 caratteri al secondo, oltre 20 l'editor segna errore;
- **durata minima** 0,83 s;
- l'a capo non lascia mai un articolo o una preposizione in fondo alla riga;
- i tagli cadono dove la frase respira (punteggiatura, pause), non a metà di un gruppo di parole.

Ogni sottotitolo conserva le **parole con i tempi** di Whisper: servono per la parola evidenziata
nei reel e per dividere un sottotitolo nel punto giusto. Quando il testo cambia, le parole si
riallineano al testo nuovo (`core/word_timing.py`).

---

## 6. La traduzione

Codice in `core/translation*.py`, `core/translator.py`, `core/translate_project.py`. Design
completo: [`docs/superpowers/specs/2026-12-01-traduzione-design.md`](superpowers/specs/2026-12-01-traduzione-design.md).

### Il modello

**Gemma 4** di Google (licenza Apache 2.0) in formato GGUF, eseguito in locale con
**llama.cpp** (pacchetto `llama-cpp-python`; su Mac Apple Silicon usa la GPU con Metal). Il
modello si sceglie in base alla memoria del computer:

| Memoria | Modello | Peso |
|---|---|---|
| sotto i 16 GB | Gemma 4 E4B Q4_0 | 4,6 GB |
| da 16 GB | Gemma 4 E4B Q8_0 | 8 GB |
| da 24 GB | Gemma 4 26B-A4B Q4_0 | 14,6 GB |

Si scarica una volta da Hugging Face, dopo una domanda all'avvio (versione fissata e controllo
SHA-256). Si può anche indicare a mano un `.gguf` già sul disco.

### Il flusso

```mermaid
sequenceDiagram
    participant U as Utente
    participant P as Progetto
    participant W as Whisper
    participant G as Gemma 4
    U->>P: Avvia (video inglese, sottotitoli in italiano)
    P->>W: trascrizione
    W-->>P: sottotitoli in inglese + lingua rilevata
    P->>P: autosave subito
    P->>W: libera la memoria
    P->>G: traduzione (quando è il suo turno)
    G-->>P: righe italiane, a blocchi
    P-->>U: Risultato tradotto
```

1. Si trascrive nella lingua del video. Se la lingua dei sottotitoli è diversa, la traduzione
   parte da sola; il progetto trascritto viene salvato subito nell'autosave.
2. Whisper esce dalla memoria prima che entri Gemma: su 8 GB non ci stanno tutti e due.
3. Le righe si mandano al modello **a blocchi di 25**, con un prompt che chiede una traduzione
   naturale e la lunghezza giusta per ogni riga.
4. **Film**: sottotitolo per sottotitolo, tempi invariati. Una frase spezzata su più
   sottotitoli si traduce intera ("Io e Vincent / saremmo stati soddisfatti", non "avremmo
   bastato") e torna negli stessi sottotitoli, coi loro tempi, tagliata mai dopo un articolo
   o una preposizione.
   **Reel e Dinamico**: la frase intera si traduce e si ridivide dentro il suo intervallo di
   tempo, con la punteggiatura leggera.
5. Le righe tradotte che superano il limite di lettura, anche di poco, si rimandano al
   modello per **accorciarle**.
6. Ogni sottotitolo tradotto tiene l'**originale** (`source_text`): l'editor lo mostra con
   "Mostra originale", e l'esportazione può dare l'originale o le due lingue insieme.

### Interruzioni, crash e cache

- Ogni blocco tradotto va subito in una **cache** (`translations/` nella cartella cache, 30
  giorni). Dopo un annullamento o un crash, rilanciando la traduzione le righe già fatte non
  tornano al modello.
- La chiave della cache comprende lingua d'origine, glossario e versione del prompt: cambiando
  uno di questi si ritraduce.
- **Interrompi** ferma anche la risposta a metà; il blocco interrotto non va in cache.
- Le righe vuote o i rifiuti del modello ("I can't translate…") non vanno in cache: si
  richiedono una volta, poi resta l'originale.

### Dall'editor

Un SRT importato o un progetto non tradotto si traduce dal menu **Modifica → Traduci in
italiano…**: si sceglie la lingua dell'originale, e alla fine i sottotitoli tradotti entrano con
un solo passo di annullamento.

### Velocità

Su un Mac M1 con 8 GB servono **2–4 secondi per sottotitolo**. Quasi tutto il tempo va nel
generare il testo. Il modello (~5 GB) viene letto dal file attraverso la memoria del sistema:
se altre app pesanti sono aperte, macOS lo butta fuori e lo rilegge dal disco a ogni parola,
e si passa da 2,2 a 3,7 secondi. La flash attention di llama.cpp è accesa: circa il 12 % più
veloce, a testo identico. L'app impara la velocità vera e la usa per le stime.

---

## 7. L'editor

```
┌───────────────────────────────┬──────────────────────────────┐
│  Monitor video                │  Inspector                   │
│  (sottotitoli sopra)          │  testo · inizio · fine       │
├───────────────────────────────┤  voce · avvisi               │
│  Forma d'onda + corsia dei    │                              │
│  sottotitoli                  │                              │
├───────────────────────────────┴──────────────────────────────┤
│  Tabella: # · inizio · fine · durata · testo · (originale)   │
└──────────────────────────────────────────────────────────────┘
```

- **Tabella** (`ui/subtitle_timeline.py`): modifica diretta di testo e tempi; segnala
  sovrapposizioni, sottotitoli troppo veloci, troppo brevi o troppo lunghi.
- **Inspector**: tempi al millisecondo, testo su più righe, voce. Non tocca mai i dati da solo:
  manda una richiesta e l'editor crea il comando annullabile.
- **Forma d'onda**: clic per spostarsi, trascinare per lo scrub, rotella o due dita per
  scorrere, ⌘ + rotella o pizzico per lo zoom.
- **Corsia dei sottotitoli**, come in un programma di montaggio: trascinare un bordo cambia
  inizio o fine, trascinare il blocco lo sposta (con aggancio al playhead e ai vicini),
  lasciarlo su un altro scambia i testi, lasciarlo in una pausa lo sposta lì; disegnare nella
  corsia vuota crea un sottotitolo nuovo. **I** e **O** mettono inizio e fine al playhead.
- **Revisione**: le parole incerte di Whisper sono evidenziate finché la riga non si modifica;
  il controllo ortografico italiano sottolinea i refusi, con suggerimenti e "Aggiungi al
  dizionario". Le parole del glossario della Home contano come giuste.
- **Timeline grande** (⌘⇧E): monitor sopra e forma d'onda a tutta larghezza.
- **Schermo intero** del video con i sottotitoli: doppio clic sul monitor.
- Tutto si fa anche da tastiera; l'elenco completo delle scorciatoie è nel README e in
  `CLAUDE.md`.

---

## 8. L'esportazione

Codice in `core/export_formats.py` (una sola tabella dei formati), `ui/export_tab.py`,
`core/burn_in.py`, `core/subtitle_render.py`.

### File di sottotitoli

| Formato | Per cosa |
|---|---|
| **SRT** | lo standard universale (⌘S) |
| **VTT** | video sul web |
| **TXT** | solo il testo, senza tempi |
| **ASS** | stili avanzati |
| **.v2srt** | il progetto completo, da riaprire (⌘⇧S) |

Di un progetto tradotto, la riga **Lingua** della tab Esportazione sceglie **Italiano**,
**Originale** o **Italiano e originale** (italiano sopra, originale sotto). Il `.v2srt` salva
sempre tutto, qualunque lingua sia scelta.

Le scorciatoie **YouTube Studio**, **Vimeo** e **Premiere / DaVinci** copiano o salvano l'SRT
pronto per quei programmi.

### Video con i sottotitoli impressi

```mermaid
flowchart LR
    A[Sottotitoli] --> B[Qt disegna ogni sottotitolo<br/>in un PNG trasparente]
    B --> C[FFmpeg sovrappone i PNG<br/>al video nei loro tempi]
    C --> D[MP4]
```

- Il disegno è lo stesso dell'anteprima dell'editor: quello che si vede è quello che esce.
- **Stili**: Classico (riquadro scuro), Grande, Contorno, **Parola evidenziata** (per i reel:
  un'immagine per parola, la parola detta in quel momento si accende). Un reel parte con la
  parola evidenziata, un film con il classico; lo stile si salva nel progetto.
- Nei video verticali i sottotitoli stanno sopra i pulsanti dei social.
- **Codifica**: sul Mac l'encoder hardware (VideoToolbox) al bitrate della sorgente; se non va
  si prova libx264, poi gli altri. Un video **HDR** dell'iPhone resta HDR (HEVC a 10 bit, colori
  della sorgente copiati). L'audio si copia senza ricodificarlo quando possibile.
- Si fa così, e non con i filtri `subtitles` o `drawtext` di FFmpeg, perché l'FFmpeg di
  Homebrew non li ha.

### Esportare non è salvare

Solo il `.v2srt` salva il progetto. Un SRT esportato perde voci, stile e testo originale: per
questo, dopo un'esportazione, chiudendo l'app chiede ancora se salvare il progetto.

---

## 9. Il progetto, i salvataggi e l'annullamento

### Cosa c'è in un progetto

Un **sottotitolo** (`core/subtitle_model.py`, classe `Subtitle`) contiene:

| Campo | Cosa |
|---|---|
| `start`, `end`, `text` | tempi in secondi e testo |
| `words` | parole con i tempi di Whisper |
| `asr_text`, `uncertain` | testo scritto da Whisper e parole incerte |
| `speakers` | chi parla (una voce, o due per un dialogo) |
| `source_text`, `source_words` | l'originale, se il sottotitolo è tradotto |

Il **progetto** (`SubtitleProject`) aggiunge il percorso del video, i nomi delle voci, lo stile
dei sottotitoli, il formato, le lingue e il modello di traduzione usato.

### Il file `.v2srt`

È un JSON con tutti questi campi (`core/v2srt_io.py`). I campi nuovi sono facoltativi, quindi i
progetti vecchi si aprono sempre.

### Autosave

Ogni 2 minuti, e subito dopo una trascrizione o una traduzione, il progetto si salva in
`autosave_<processo>_<scheda>.v2srt` nella cartella cache. Dopo un crash, al riavvio l'app
propone di recuperarlo. Ogni copia dell'app ha i suoi file, così due copie aperte non si
pestano i piedi.

### Annullamento

Ogni modifica ai sottotitoli è un comando nella pila di annullamento di Qt
(`core/undo_commands.py`): testo, tempi, dividi, unisci, sposta, scambia, rinomina una voce,
cambia stile, traduci dall'editor. Annullare non ha limiti.

### Domande prima di perdere lavoro

Chiudere una scheda, l'app o avviare un altro video nello stesso progetto chiede **Salva / Non
salvare / Annulla** se ci sono modifiche o un risultato mai salvato come progetto.

---

## 10. Più progetti, più copie dell'app e la memoria

Su un computer da 8 GB Whisper e Gemma non ci stanno insieme. Per questo c'è una **coda**
(`ui/progress_widget.py`, `_Activity`):

- una **traduzione** aspetta che finisca ogni altro lavoro;
- una **trascrizione** aspetta solo le traduzioni; due trascrizioni possono andare insieme;
- quando la traduzione parte, Whisper viene tolto dalla memoria.

La stessa regola vale fra **copie dell'app aperte insieme** (su Windows ogni apertura è un
processo nuovo): le copie si coordinano con piccoli file di serratura nella cartella `locks/`
(`core/work_locks.py`). Chi aspetta mostra "In attesa dell'altro progetto…" e riprova da solo.

Il **download** di un modello non entra nella coda: non occupa memoria e parte subito.

---

## 11. I modelli e dove stanno le cose

### Modelli

| Modello | Da dove | Dove finisce |
|---|---|---|
| Whisper (tiny … large-v3) | Hugging Face, alla prima trascrizione, dopo una domanda | cache di Hugging Face (`~/.cache/huggingface/hub`) |
| Gemma 4 | Hugging Face, alla prima traduzione, dopo una domanda | cache di Hugging Face |
| Voci (sherpa-onnx) | `tools/scarica_modelli_voci.py`, lanciato da `install.sh` e `setup_windows.bat`; nell'app compilata sono inclusi | `_build_speakers/` (sviluppo) |
| Silero VAD | incluso in faster-whisper | — |

I download girano in un processo a parte: **Annulla** lo ferma davvero, e il download
interrotto riparte da dove era arrivato.

### Cartelle

| Cosa | macOS | Windows |
|---|---|---|
| Log (`videosrt.log`), autosave, cache delle traduzioni, serrature | `~/Library/Caches/VideoSRT` | `%LOCALAPPDATA%\VideoSRT` |
| Impostazioni (finestra, ultime scelte, velocità misurate, recenti) | `~/Library/Preferences/com.videosrt.v2.plist` | registro, `HKCU\Software\VideoSRT\v2` |

Su Linux la cartella cache è `~/.cache/VideoSRT`.

---

## 12. Il codice

### La mappa

```
app/
├── main.py               avvio, splash, autotest (--self-test)
├── engine.py             la pipeline di trascrizione
├── platform_support.py   l'unico posto che sa su che sistema gira
├── core/                 la logica, senza interfaccia
│   ├── subtitle_model.py         sottotitoli e progetto
│   ├── subtitle_layout.py        impaginazione e regole di lettura
│   ├── transcription_config.py   impostazioni e profili .vsrtconfig
│   ├── transcription_worker.py   thread della trascrizione
│   ├── diarization.py            chi parla
│   ├── whisper_models.py         catalogo, consiglio e download dei modelli Whisper
│   ├── translation*.py           prompt, cache, modelli, ridivisione delle frasi
│   ├── translator.py             il collegamento con llama.cpp
│   ├── translate_project.py      traduzione di un progetto intero
│   ├── language_versions.py      esportare italiano, originale o bilingue
│   ├── export_formats.py         la tabella dei formati
│   ├── srt_io.py, v2srt_io.py    lettura e scrittura dei file
│   ├── burn_in.py                video con i sottotitoli impressi
│   ├── subtitle_render.py        disegno dei sottotitoli (anteprima e video)
│   ├── undo_commands.py          i comandi annullabili
│   ├── spelling.py               ortografia e parole incerte
│   ├── timing_edit.py            regole per i tempi a mano
│   ├── word_timing.py            tempi delle parole
│   ├── work_locks.py             coda fra copie dell'app
│   └── audio_player.py           riproduzione e seek
├── ui/                   l'interfaccia (PySide6)
│   ├── main_window.py            finestra, menu, schede dei progetti
│   ├── project_widget.py         un progetto: le tre tab e il loro stato
│   ├── home_widget.py, progress_widget.py, result_widget.py
│   ├── workspace.py, subtitle_timeline.py, inspector_widget.py, waveform_widget.py
│   ├── preview_area.py, transport_bar.py
│   ├── export_tab.py, export_panel.py, export_dialogs.py
│   └── theme.py, brand.py, icons.py, widgets.py, prefs.py
└── tests/                circa 1500 test (pytest, interfaccia senza schermo)
packaging/                setup e build per macOS (Apple Silicon, Intel) e Windows
tools/                    misure e clip di prova
docs/                     questa guida, design, piani, media del README
```

### Le regole che tengono in piedi tutto

- `core/` non importa mai da `ui/`: la logica si prova senza finestre.
- Tutto ciò che dipende dal sistema operativo sta in `platform_support.py`.
- Ogni modifica ai sottotitoli passa dalla pila di annullamento.
- I colori vengono dai token del tema (`ui/theme.py`), mai scritti a mano: così chiaro e scuro
  funzionano ovunque.
- Interfaccia, commenti e docstring in italiano; nomi nel codice in inglese.
- Ogni bug corretto ha un test che prima falliva.

Le trappole note (seek a player fermo, avanzamento a blocchi di Whisper, PyInstaller, firma
macOS, FFmpeg nell'app…) sono spiegate una per una in [`CLAUDE.md`](../CLAUDE.md).

---

## 13. Test, CI e build

- **Test**: `QT_QPA_PLATFORM=offscreen python -m pytest -q` dalla root. L'interfaccia gira senza
  schermo; i modelli veri non servono (i test usano worker finti, impostazioni isolate e una
  cache di Hugging Face vuota). Alcuni test con media veri si saltano se manca FFmpeg.
- **Lint**: `ruff check app`.
- **CI** (`.github/workflows/ci.yml`): lint e test a ogni push su macOS, Windows e Ubuntu.
- **Build** (`.github/workflows/build.yml`, a mano o sui tag `v*`): compila l'app per macOS
  Apple Silicon e Windows e lancia l'autotest dell'app finita; gli artefatti si scaricano
  dalla pagina dell'esecuzione.
- **Autotest** (`app/self_test.py`, `--self-test`): controlla nell'app compilata FFmpeg e i suoi
  encoder, CTranslate2, il VAD, Qt Multimedia, i font, il download in un processo a parte, la
  traduzione se c'è, ed esporta un piccolo video.
- **Build in locale**: `bash packaging/macos/apple-silicon/build.sh`,
  `bash packaging/macos/intel/build.sh`, `python packaging\windows\build_windows.py`. Dettagli
  in [`packaging/`](../packaging/README.md).

---

## 14. Strumenti di misura

In `tools/`, per decidere con i numeri prima di cambiare il motore:

| Script | Cosa fa |
|---|---|
| `prepara_fleurs.py` | prepara clip italiane con il testo di riferimento (FLEURS, CC-BY 4.0) |
| `benchmark.py` | trascrive una cartella di clip e misura errori (WER), punteggiatura, tempi; confronta prima e dopo una modifica |
| `traduzione_prova.py` | misura qualità (chrF) e velocità della traduzione su clip con riferimento |
| `diarizza_prova.py` | mostra chi parla in una clip |
| `scarica_modelli_voci.py` | scarica i modelli delle voci, con controllo SHA-256 |

Le misure fatte finora sono in [`docs/plans/`](plans/).

---

## 15. Limiti noti

- **Traduzione su 8 GB**: lenta se il computer è carico (vedi [sezione 6](#velocità)). Gli
  errori che restano (gergo, insulti, qualche frase forzata) dipendono dal modello da 4 miliardi
  di parametri; un modello più grande richiede più memoria.
- **Traduzione su Windows e Mac Intel**: `llama-cpp-python` va installato a mano.
- **Lingue**: la traduzione va solo verso l'italiano, da inglese, spagnolo, francese e tedesco.
- **App non firmata**: al primo avvio di una copia compilata altrove macOS e Windows chiedono
  conferma.
- **Whisper sul Mac** usa il processore, non la GPU: la versione per GPU di Apple è ancora
  sperimentale e non è stata misurata.

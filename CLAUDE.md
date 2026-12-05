# CLAUDE.md — Video → SRT v2

Guida per lavorare su questo repository (anche con Claude Code).

## Progetto

App desktop per **trascrizione automatica italiana** di video/audio + **editor SRT** integrato.
Una sola codebase (`app/`) per macOS ARM, macOS Intel e Windows. Stack: **PySide6** +
**faster-whisper** (CTranslate2, modello large-v3) + FFmpeg. Python 3.9+ (sintassi compatibile).
Lingua: UI, docstring e commenti in **italiano**; nomi di variabili/funzioni/classi in inglese.

## Struttura

```
app/                          # tutta l'applicazione
├── main.py                   # entry point, splash, avvio robusto (--self-test)
├── self_test.py              # autotest dell'app compilata (ffmpeg, VAD, Qt, export)
├── engine.py                 # pipeline di trascrizione (ffmpeg, VAD, faster-whisper)
├── platform_support.py       # UNICO punto dipendente dal sistema operativo
├── pyi_rth_threads.py        # runtime hook PyInstaller (thread OMP/CT2)
├── requirements.txt          # dipendenze runtime
├── assets/                   # app.icns, app.ico, app_512.png: rigenerati da make_icon.py
├── core/                     # logica senza UI
│   ├── subtitle_model.py     # Subtitle / SubtitleProject
│   ├── subtitle_table_model.py  # QAbstractTableModel, parse/format timestamp, issues
│   ├── undo_commands.py      # QUndoCommand per ogni modifica
│   ├── srt_io.py, v2srt_io.py   # lettura/scrittura SRT/VTT/TXT/ASS e progetto .v2srt
│   ├── export_formats.py     # formati di esportazione (etichetta, filtro, scrittura): unica tabella
│   ├── language_versions.py  # progetto tradotto esportato in italiano, originale o bilingue
│   ├── transcription_worker.py  # QThread che chiama engine
│   ├── transcription_config.py  # configurazione .vsrtconfig (decodifica, glossario, VAD, leggibilità, voci)
│   ├── diarization.py        # chi parla e quando (sherpa-onnx) e voce di ogni parola
│   ├── whisper_models.py     # catalogo modelli, modello consigliato (RAM/GPU), cache HF, download
│   ├── translation*.py, translator.py, translate_project.py  # traduzione locale (vedi Trappole)
│   ├── burn_in.py            # video MP4 con i sottotitoli impressi (Qt disegna, ffmpeg overlay)
│   ├── subtitle_render.py    # disegno dei sottotitoli sul video: uno solo per anteprima e burn-in
│   ├── spelling.py           # ortografia italiana (pyspellchecker) e parole incerte di Whisper
│   ├── timing_edit.py        # regole per cambiare i tempi a mano (trascinamento, tasti I/O)
│   ├── word_timing.py        # tempi delle parole di un sottotitolo, riallineati a testo e tempi attuali
│   ├── audio_player.py       # player/anteprima audio
│   └── constants.py
├── ui/                       # interfaccia
│   ├── theme.py              # token colore, stylesheet, MANAGER (tema chiaro/scuro)
│   ├── brand.py              # marchio: icona dell'app e splash di avvio (un solo disegno)
│   ├── main_window.py, workspace.py, project_widget.py
│   ├── project_tab_bar.py, tab_bar.py
│   ├── home_widget.py, progress_widget.py, result_widget.py, widgets.py, prefs.py
│   ├── editor_tab.py, subtitle_timeline.py, inspector_widget.py, find_replace_dialog.py
│   ├── review_marks.py       # disegno di parole incerte ed errori (tabella e Inspector)
│   ├── preview_area.py, transport_bar.py, waveform_widget.py
│   ├── export_dialogs.py     # dove salvare e "il file esiste già", condivisi dall'esportazione
│   └── export_tab.py, export_panel.py, placeholder_widget.py
└── tests/                    # pytest (UI offscreen)
packaging/                    # script di setup/build (README.md: tabella per piattaforma)
├── macos/                    # build_mac.py condiviso, install.sh, setup_mac.sh, .pkg, ...
│   ├── apple-silicon/build.sh   # build arm64
│   └── intel/build.sh           # build x86_64 (Rosetta); ffmpeg statico in intel/bin/
└── windows/                  # build_windows.py, setup_windows.bat
docs/                         # specifiche, piani, riferimenti di design, media del README
pyproject.toml                # solo config pytest + ruff (non è un pacchetto installabile)
requirements-dev.txt          # pytest, ruff
.github/workflows/ci.yml      # lint + test su macOS, Windows, Linux
.github/workflows/build.yml   # build macOS/Windows + autotest (a mano o sui tag v*)
```

## Regole di architettura

- `core/` non importa mai da `ui/`. `platform_support.py` non importa `core`, `ui` né `engine`
  (PySide6 solo dentro le funzioni che ne hanno bisogno).
- Nessun `if sys.platform` / `platform.system()` fuori da `platform_support.py`
  (font, cache, ffmpeg, scorciatoie, "reveal in file manager", estensioni native).
- `from __future__ import annotations` in ogni modulo; type hint; 4 spazi; ~100 colonne.
- Niente `print()` nel codice applicativo: `logging.getLogger(__name__)`.
- Nessun colore esadecimale hardcoded nei widget: token di `ui/theme.py` (`theme.c("nome")`),
  e reazione a `theme.MANAGER.theme_changed`.
- Ogni modifica ai sottotitoli passa dal `QUndoStack`; `apply_edit_raw` è l'unica via per
  toccare il modello senza handler (usata da undo/redo).
- Non cambiare i valori di tuning di Whisper/VAD/ffmpeg senza una ragione esplicita.
- Ogni bug corretto ha un test che fallisce prima e passa dopo (se testabile senza modello).
- Import: stdlib → PySide6 → core → ui. `camelCase` solo per override Qt.

## Comandi

Setup (dalla root): `python -m venv .venv && source .venv/bin/activate` (Windows: `.venv\Scripts\activate`), poi
`pip install -r app/requirements.txt -r requirements-dev.txt`.

| Cosa | Comando (dalla root) |
|---|---|
| Avvio | `python app/main.py` |
| Test | `QT_QPA_PLATFORM=offscreen python -m pytest -q` |
| Lint | `ruff check app` |
| Build macOS | `bash packaging/macos/apple-silicon/build.sh` · Intel: `bash packaging/macos/intel/build.sh` |
| Build Windows | `python packaging\windows\build_windows.py` |

Output build in `dist/`, `build/`; modello da includere in `_build_model/` (tutti nella root). Dettagli: `packaging/*/README.md`.
CI: stessi `ruff check app` + `pytest` su macOS/Windows (Python 3.11) e Ubuntu (Python 3.12: con
3.11 PySide 6.12 su Linux esaurisce i riferimenti a None e il processo si ferma), senza faster-whisper.

## Shortcut (⌘ su macOS = Ctrl altrove; etichette via `platform_support.shortcut_label`)

Verificate da `app/tests/test_shortcuts_audit.py` (sequenze vere, focus su tabella, ricerca,
testo dell'Inspector, forma d'onda, Home/risultato ed Esportazione).

| Shortcut | Azione |
|---|---|
| Ctrl+Z / Ctrl+Shift+Z | Undo / Redo (in un campo di testo agiscono sul campo) |
| Ctrl+K / Ctrl+M / Ctrl+Shift+K | Dividi / Unisci col successivo / Elimina selezionati (solo Editor) |
| Canc / ⌫ (focus sulla tabella) | Elimina selezionati |
| Ctrl+F / Ctrl+Alt+F | Trova (ricerca inline) / Trova e sostituisci (Windows/Linux anche Ctrl+H) |
| Ctrl+I | Mostra/nascondi Inspector (solo Editor) |
| Ctrl+Shift+E | Timeline grande: monitor sopra, forma d'onda a tutta larghezza, zoom 15 s (solo Editor; anche dal pulsante del trasporto) |
| Ctrl+Invio (testo dell'Inspector) | Applica il testo |
| Ctrl+O / Ctrl+N | Apri file / nuova trascrizione |
| Ctrl+S / Ctrl+E | Esporta SRT / apri tab Esportazione |
| Ctrl+Shift+S | Salva progetto `.v2srt` |
| Ctrl+Shift+T / Ctrl+W | Nuovo / chiudi tab progetto (Ctrl+W solo nella finestra principale; nel dialog Trova lo chiude) |
| Ctrl+Shift+] / [ — anche Ctrl+Tab / Ctrl+Shift+Tab (mac ⌃Tab / ⌃⇧Tab) | Tab progetto successivo / precedente |
| Ctrl+Shift+L | Cambia tema chiaro/scuro |
| Meta+Ctrl+F (mac ⌃⌘F) / F11 | Schermo intero |
| Space / K / J / L | Play-Pausa / pausa / seek −2 s / play (solo con l'Editor visibile; mai mentre si scrive; Spazio su un pulsante lo preme) |
| ← / → | Seek ±1 s (sullo slider del volume lo regolano) |
| Shift+← / Shift+→ | Sottotitolo precedente / successivo |
| I / O | Inizio / fine del sottotitolo al playhead (il selezionato; in una pausa: il prossimo per I, il precedente per O — `core.timing_edit.mark_target`) |
| Forma d'onda col focus | ←/→ ±1 s, Home/Fine inizio/fine, +/− zoom, 0 tutta la durata |

Forma d'onda col mouse/trackpad: rotella o due dita (verticale e orizzontale) = scorrimento
(solo con zoom, il playhead non si muove); Ctrl/⌘ o Alt + rotella e pizzico = zoom attorno al
cursore; doppio clic sulla forma d'onda = tutta la durata; clic = seek; tenere premuto e
trascinare sulla forma d'onda = scrub (il playhead segue il mouse e resta dove lo si lascia;
oltre i bordi la vista scorre); ⌥/Alt + trascinamento = scorrimento della vista. Nella corsia
dei sottotitoli: trascinare un bordo di un blocco = inizio o fine, trascinarne il centro =
spostarlo (aggancio a playhead e vicini entro 8 px, Maiusc lo toglie, Esc annulla; non sotto
0,2 s: regole in `core.timing_edit`); al rilascio un solo passo di annullamento
(`SubtitleTimeline.set_timing`). Portato oltre i vicini: lasciato sopra un altro blocco i
due si scambiano il testo, i tempi restano (`swap_texts`); lasciato in una pausa ci entra se
c'è posto e la riga cambia posto (`move_subtitle`), altrimenti torna indietro. Trascinare
nella corsia vuota o doppio clic lì = sottotitolo nuovo dentro quella pausa (2 s col doppio
clic), selezionato con il cursore nel testo dell'Inspector (`create_subtitle`).

Home: le impostazioni di trascrizione non scorrono; la finestra non scende sotto l'altezza che
servono (`MainWindow._fit_min_height`; lo spazio libero è senza barra del titolo, e la finestra
torna dentro lo schermo sopra il Dock). Solo su uno schermo più basso di così diventano
scorrevoli come ultima risorsa (`HomeWidget.set_scroll_fallback`), invece di schiacciarsi. Il bordo tra Sorgente e Impostazioni si trascina
(impostazioni 380–600 px, sorgente almeno 440 px; larghezza in `home/settings_width`); con la
colonna stretta i formati della zona di rilascio vanno a capo per gruppi.

Video: il bordo tra monitor e forma d'onda si trascina (larghezza ricordata in
`workspace/monitor_width`); pulsante del trasporto o doppio clic sul video = schermo intero con i
sottotitoli (Esc, F o doppio clic per uscire; Spazio play/pausa, ←/→ ±1 s). Dopo uno scorrimento manuale
l'auto-scroll del playhead resta sospeso per 2 s (`FOLLOW_HOLD_S`); un seek esplicito lo riattiva.

## Trappole note

- **Seek in pausa**: `AudioPlayer.seek` emette subito `seeked` e poi `position_changed` (in pausa
  il backend non notifica; prima del caricamento il seek resta in sospeso). `seeked` sposta la
  selezione della tabella anche dove il follow della riproduzione (`_follow_blocked`) è sospeso.
  Col player fermo (appena aperto, dopo Stop, a fine video) Qt non decodifica il fotogramma:
  `_set_position` sposta e poi mette in pausa (prima no: la pausa annuncerebbe la posizione
  vecchia e sposterebbe la selezione).
- **Uscita audio**: `QAudioOutput` resta sul dispositivo che era di sistema quando è stato creato.
  `AudioPlayer` segue `QMediaDevices.audioOutputsChanged` e ricontrolla a ogni `play()` (cuffie
  Bluetooth collegate dopo l'apertura del progetto: in cuffia non si sentiva nulla).
- **Avanzamento a blocchi**: faster-whisper restituisce i segmenti solo a fine di ogni finestra
  di 30 s, quindi `on_progress` arriva a scatti (su file lunghi minuti senza aggiornamenti).
  La schermata Progress mostra il tempo trascorso (timer da 1 s), fa salire la percentuale
  con `SmoothProgress` (velocità misurata, al massimo un blocco, mai oltre il 90 %, mai
  indietro) e scrive nel log ogni frase appena trascritta (`on_text` → `worker.text`).
  Il primo blocco (30 s di parlato, più di metà di una clip da un minuto) sale con la velocità
  attesa: `on_audio` → `worker.audio` (secondi di parlato dopo il VAD, prima di decodificare) e
  `expected_speed(modello)`, misurata a fine trascrizione e salvata in QSettings
  (`progress/secs_per_speech_s/<modello>`). I worker finti nei test devono avere anche i
  segnali `text` e `audio`.
- **Tasti di riproduzione**: sono QShortcut della timeline (contesto finestra). Se il widget col
  focus usa quel tasto (campo di testo, Spazio su pulsanti/interruttori, frecce sul volume) il
  tasto gli viene restituito (`ui.widgets.focus_owns_key`); widget custom attivabili con Spazio:
  proprietà `spaceActivates`.
- **Inspector passivo**: non modifica il modello; emette segnali `(row, valore)` e l'editor crea
  il comando. Se scrivesse direttamente: dataChanged → refresh → editingFinished → loop infinito.
- **Timestamp in due formati**: `srt_io.format_timestamp_srt` → `HH:MM:SS,mmm` (virgola, standard SRT);
  `subtitle_table_model.format_timestamp` → `MM:SS.mmm` (UI). `parse_timestamp` accetta più formati
  e ritorna `None` se non parsabile (`setData` scarta).
- **Snapshot undo**: nei `QUndoCommand` usare `dataclasses.replace(sub)` per copiare il sottotitolo,
  altrimenti le modifiche successive contaminano lo stato salvato.
- **Il worker non scrive l'SRT**: i segmenti tornano alla UI per l'editing; scrive solo l'esportazione.
- **Una sola strada per esportare**: finestra Esporta (⌘S), tab Esportazione, menu dell'editor e
  Salva progetto (⇧⌘S) usano `core.export_formats` e `ui.export_dialogs`
  (`ProjectWidget._save_as`). Un formato nuovo si aggiunge solo in `FORMATS`.
  Solo il `.v2srt` salva il progetto (`_mark_saved`): un SRT/VTT/TXT/ASS esportato perde voci,
  stile e originali, quindi chiudere chiede ancora di salvare. Di un progetto tradotto la tab
  Esportazione esporta italiano, originale o bilingue (`core.language_versions`); il `.v2srt`
  salva sempre il progetto com'è (`ExportTab.project_subtitles`).
- **Chi parla** (`core.diarization`, piano in `docs/plans/dialoghi-e-personaggi.md`): con
  `speakers` ≠ "off" il motore diarizza l'audio **originale** (non quello ripulito per
  Whisper) con sherpa-onnx, ogni parola prende la voce del turno con più sovrapposizione,
  l'impaginazione taglia a ogni cambio di voce e `make_dialogues` unisce due battute brevi e
  complete in "- …\n- …" (guida Netflix: trattino e spazio su entrambe le righe, una voce per
  riga; mai nei reel). `Subtitle.speakers` = una voce, o due per un dialogo; i nomi stanno nel
  modello della tabella e in `SubtitleProject.speaker_names` (.v2srt, campi facoltativi).
  L'a capo dell'esportazione rispetta gli a capo già presenti (dialoghi). Mai bloccante:
  senza sherpa-onnx o modelli i sottotitoli escono senza voci. Modelli in `_build_speakers/`
  (`tools/scarica_modelli_voci.py`, SHA-256, lanciato anche da `install.sh` e
  `setup_windows.bat`), inclusi nell'app in `speaker_models/`;
  `tools/diarizza_prova.py` mostra chi parla su una clip. Predefinito "off".
  Nella Home la riga sotto il menu dice perché non è disponibile o quanto costa
  (`SPEAKER_SECS_PER_MIN`, ~10 s per minuto di audio); resta anche con REEL (interviste).
- **Traduzione** (design in `docs/superpowers/specs/2026-12-01-traduzione-design.md`, misure in
  `docs/plans/traduzione-fase0-risultati.md`): video in un'altra lingua → sottotitoli italiani,
  in locale con Gemma 4 scelto in base alla memoria (`core.translation_models.MODELS`:
  E4B Q4_0 4,6 GB sotto i 16 GB, E4B Q8_0 8 GB da 16, 26B-A4B Q4_0 14,6 GB da 24; si usa il
  migliore già scaricato che ci sta, `current_key`; nei test la memoria è fissa a 8 GB),
  da Hugging Face, scaricato una volta dopo la domanda all'avvio, oppure un `.gguf` scelto a mano in
  `translation/model_path`) via llama-cpp-python (`core.translator.LlamaTranslator`, turni
  `<|turn>user … <turn|>`: `gemma4_turn`; flash attention accesa: ~12 % più veloce a testo
  identico). Su 8 GB la velocità dipende dalla RAM libera: il modello (~5 GB, letto dal
  file) con altre app aperte viene riletto dal disco, da 2,2 a 3,7 s per sottotitolo. Flusso: Avvia → trascrizione → (`language` del
  worker, `needs_translation`) → autosave subito → `TranslationWorker`, che parte quando nessun
  altro progetto lavora (coda in `ui.progress_widget._Activity`: una traduzione aspetta ogni
  altro lavoro, una trascrizione aspetta solo le traduzioni; `engine.release_model()` al
  momento della partenza: un solo modello in memoria su 8 GB). Le stesse regole valgono fra
  copie dell'app aperte insieme (su Windows ogni avvio è un processo) con le serrature di
  `core.work_locks` in `app_cache_dir()/locks` (chi è in coda riprova ogni `POLL_MS`; nei
  test una cartella a parte, `conftest.isolated_work_locks`). Il download del modello
  (`download_only`) parte subito, fuori dalla coda: non occupa memoria; finito, la
  traduzione chiede il suo turno. Interrompi ferma anche la risposta in corso
  (`Translator.stop_when`, criterio di arresto di llama.cpp; il blocco interrotto non va
  in cache) → progetto con `source_text`/`source_words` e
  `source_language`/`target_language`/`translation_model` (`source_language` è la lingua
  del video anche senza traduzione: "Traduci" la riusa e ritrova le righe in cache). Annullata
  o fallita: si apre il progetto trascritto, mai vuoto, col motivo sopra l'anteprima (gli
  avvisi che contano vanno sullo schermo, non solo nella barra di stato). Un risultato mai
  salvato come progetto conta come lavoro non salvato (`_unsaved_result`): chiudere o avviare un altro
  video nel progetto chiede Salva / Non salvare, e un nuovo Avvia svuota l'editor. Prompt "via di mezzo" e blocchi da 25
  (`core.translation`); film sottotitolo per sottotitolo, ma una frase spezzata su più
  sottotitoli si traduce intera e torna negli stessi sottotitoli coi loro tempi, tagliata in
  proporzione (`translation_reflow.split_like`; dialoghi e sottotitoli vuoti mai uniti);
  reel e Dinamico frase intera ridivisa nell'intervallo della frase (`reflow`) con
  punteggiatura leggera. Si accorcia ogni riga oltre il limite (`CONDENSE_TOLERANCE` 1,0,
  come l'editor). La velocità (`translation_speed`) si impara solo se il modello ha tradotto almeno
  metà dei sottotitoli (il resto in cache). Cache delle righe tradotte in `app_cache_dir()/translations` (30 giorni), con
  chiave che comprende lingua d'origine, glossario e `PROMPT_VERSION` (`cache_context`).
  Righe vuote o rifiuti del modello (`is_unusable`) non vanno in cache: si richiedono una
  volta, poi resta l'originale. Un `.gguf` che non è Gemma 4 usa il suo modello di chat. Editor:
  "Mostra originale" (colonna `COL_SOURCE`, `editor/show_source`) e "Traduci in italiano…"
  (menu Modifica, un solo annullamento: `ReplaceSubtitlesCommand`). Senza llama-cpp-python
  l'app trascrive e lo dice. I worker finti nei test di trascrizione devono avere anche il
  segnale `language`; quelli di traduzione `status/progress/text/finished/failed/cancelled`.
  `tools/traduzione_prova.py <clip> <modello.gguf> esito.json` misura qualità (chrF) e
  velocità su clip con riferimento.
- **Lingua "Automatica"** (`engine._detect_language`): si ascolta il parlato trovato dal VAD,
  non l'inizio del file (sigle e musica ingannavano Whisper), in fino a `DETECT_WINDOWS` punti
  distribuiti sul video. Due punti sicuri di lingue diverse = video in più lingue
  (`MIXED_LANGUAGE` "mul"): Whisper decodifica con `multilingual=True` e la traduzione
  lascia com'è quello che è già in italiano.
- **Benchmark prima/dopo**: `tools/benchmark.py <cartella clip> prima.json`, poi dopo la modifica
  `... dopo.json --confronta prima.json`: testo identico e tempi per clip (WER se c'è un
  riferimento in `<cartella>/riferimenti/`). Da usare per ogni modifica al motore. Con un
  riferimento misura anche punteggiatura (F1 di punti/? e virgole), maiuscole e WER dei primi
  30 s (zona del prompt iniziale) contro il resto; `--prompt attuale|istruzioni|nessuno` prova un
  altro prompt, `--voci auto|2…` attiva il riconoscimento di chi parla, `--riassunto a.json b.json …` confronta esecuzioni salvate. Clip di prova con
  riferimento: `tools/prepara_fleurs.py <cartella> --mb 50` (FLEURS italiano, CC-BY 4.0,
  frasi unite in clip da ~2 min).
- **Editor modificato + nuova apertura**: chiedere sempre conferma prima di sovrascrivere; una sola
  trascrizione alla volta; `_editor_loaded` in `ProjectWidget` evita doppi caricamenti.
- **PyInstaller**: solo i moduli Qt usati (`--hidden-import PySide6.Qt…`, niente `--collect-all
  PySide6`: WebEngine pesa ~650 MB), `--collect-all ctranslate2/onnxruntime` e `--paths app`;
  `--collect-all llama_cpp` solo se il pacchetto c'è (traduzione, `self_test.check_translation`).
  In app "frozen" `engine.py` cerca `ffmpeg` e `whisper_model` (solo con `--with-model`) in
  `sys._MEIPASS`.
- **Download dei modelli** (`whisper_models.run_fetch`): in un processo a parte (spawn), così
  "Annulla" lo termina davvero; i file parziali restano e il download riparte da lì. Una
  funzione sostituita a runtime (test) gira in un thread. Nell'app compilata lo prova
  l'autotest (`check_download_process`). Il modello di traduzione ha versione fissata e
  impronta SHA-256 (`MODEL["revision"]`, `MODEL["sha256"]`): se non corrisponde il file
  si toglie.
- **Modelli Whisper**: mai scaricati allo splash. La Home segna il consigliato
  (`engine.recommended_model`, da RAM/GPU) e quelli da scaricare; il download parte con la
  trascrizione dopo la conferma (`ProjectWidget._confirm_model_download`). Nei test la cache di
  Hugging Face è vuota e isolata e l'hardware è fisso (16 GB, niente GPU) — `conftest.py`.
- **Parlato saltato da Whisper**: `engine._recover_skipped_speech` ritrascrive i tratti che il VAD
  marca come parlato ma senza parole, **anche col filtro VAD spento** (il VAD serve solo a
  trovarli). Le parole stirate oltre `subtitle_layout.MAX_WORD_S` (3 s: "con" su 16 s) non
  coprono il parlato e, se il tratto viene recuperato, sono sostituite.
  Un segmento di Whisper che scavalca il tratto recuperato viene diviso attorno a esso
  (`_drop_stretched_words`): tenuto intero, le parole recuperate finivano dopo le sue e
  si perdeva una frase (matteo con "moda lenta" nel glossario).
- **Glossario a Whisper** (`glossary_sentence`): una frase con punteggiatura nella lingua del
  video (it, en, es, fr, de, pt; altrimenti e con lingua incerta l'elenco con il punto). Un
  elenco nudo toglieva la punteggiatura dopo i 30 s; la frase italiana fissa con "Sì, è così."
  finiva copiata nei video inglesi ("È così.", l'elenco dei nomi in Dune 2). Misurato su 7 clip
  italiane e 6 inglesi: senza la coda l'italiano non peggiora e le intrusioni spariscono.
- **Video con sottotitoli** (`core.burn_in`): i sottotitoli sono PNG trasparenti disegnati con Qt e
  sovrapposti da ffmpeg (`overlay` + concat demuxer), perché l'ffmpeg di Homebrew non ha libass né
  freetype (niente filtri `subtitles`/`drawtext`). Encoder: VideoToolbox al bitrate della sorgente
  (minimo 4000 kbps in Full HD, in proporzione ai pixel sotto, mai sotto 300),
  poi libx264 `veryfast`, `h264_mf`, `mpeg4`: se uno fallisce si prova il successivo.
  Un video HDR (HLG dell'iPhone, PQ) resta HDR: prima HEVC a 10 bit (`hevc_videotoolbox`,
  `libx265`) e sottotitoli abbassati al bianco di riferimento; i colori dichiarati della
  sorgente si copiano sempre (senza, l'HDR esce slavato). Bitrate ×1,5 da HEVC/VP9/AV1 a
  H.264, tetto 80 Mbps. Audio copiato se è tutto AAC, tutte le tracce.
  Il disegno è `core.subtitle_render`, lo stesso dell'anteprima dell'editor: l'anteprima lo
  porta nel rettangolo del video con una scala (`paint_on_view`), quindi un nuovo stile si
  aggiunge lì e vale per entrambi. Stili pronti in `CAPTION_STYLES` (classico, grande, contorno,
  parola evidenziata), scelti nella tab Esportazione e salvati nel progetto
  (`SubtitleProject.caption_style`, `.v2srt`; la scelta passa dalla pila di annullamento,
  `CaptionStyleCommand`, così conta come modifica non salvata); un reel (anche dinamico) parte da "parola
  evidenziata", un film da "classico". Con la parola evidenziata l'esportazione fa un'immagine per parola
  (`burn_in.caption_frames`, tempi da `word_timing.word_spans`) e l'anteprima evidenzia la
  parola al playhead (`word_timing.active_word`).
- **Formati** (`transcription_config.FORMAT_PRESETS`): film (2 righe da 42), reel (1 riga da
  32), dinamico (1 riga, al massimo 3 parole: `ReadabilityLimits.max_words` →
  `LayoutRules.max_words`; con un limite di parole `_plan_block` non penalizza i
  sottotitoli brevi). Reel e dinamico hanno la punteggiatura leggera (`SOCIAL_FORMATS`).
  Nella Home: pulsanti FILM e REEL con l'icona "i" (spiegazione in `FORMAT_INFO`); con REEL
  compare l'interruttore "Dinamico" (`home_widget._FormatPicker`).
- **Parole con i tempi** (`Subtitle.words`, `core.word_timing`): la trascrizione salva le parole
  di Whisper `(inizio, fine, testo)` in ogni sottotitolo (`.v2srt` compreso). Non si leggono
  direttamente: `word_spans(sub)` le riallinea al testo e ai tempi attuali (parole cambiate
  o nuove prendono il tempo libero in proporzione ai caratteri). Dividi taglia all'inizio
  della prima parola della seconda metà; unisci concatena; spostare tutto il sottotitolo
  (trascinamento, `move_subtitle`) sposta anche le parole (`ShiftWordsCommand`).
- **Parole incerte e ortografia** (`core.spelling`): ogni sottotitolo trascritto porta
  `asr_text` (testo di Whisper) e `uncertain` (parole con probabilità < `UNCERTAIN_PROB` 0,5).
  Le incerte si evidenziano solo finché `text == asr_text` (nessuno stato da azzerare: l'undo
  le riporta); dividi/unisci conservano `asr_text`. Il dizionario di pyspellchecker non ha
  morfologia: le parole di `asr_text` sono considerate giuste, quindi l'ortografia segnala
  soprattutto i refusi scritti a mano. Le parole del glossario di ogni Home aperta contano
  come giuste (`Speller.set_glossary`, finché la Home esiste). Nel build entra solo `it.json.gz`.
- **Build e firma macOS**: dopo ogni build `build_mac.py` controlla le librerie fuori dal bundle
  (`packaging/macos/check_bundle.py`) e lancia `--self-test` sull'app compilata (PATH senza
  Homebrew). Con l'hardened runtime anche gli eseguibili di supporto (ffmpeg) vanno firmati con
  `entitlements.plist`, altrimenti non caricano le librerie del bundle.
- **ffmpeg nell'app macOS**: sta in `Contents/Frameworks/ffmpeg-bin/` con le sue librerie
  (`build_mac.bundle_ffmpeg`, riferimenti `@loader_path`), mai con `--add-binary`: Qt Multimedia
  include librerie FFmpeg con gli stessi nomi (libavcodec.62…) di un'altra versione e su un Mac
  pulito ffmpeg non partiva.
- **Icona Dock macOS**: `setWindowIcon` non basta; `platform_support.set_dock_icon` usa pyobjc (Cocoa).

## Diagnostica
- Log su console e su file a rotazione `videosrt.log` in `platform_support.app_cache_dir()`
  (mac `~/Library/Caches/VideoSRT`, Windows `%LOCALAPPDATA%\VideoSRT`, Linux `~/.cache/VideoSRT`).
  Gli autosave `.v2srt` stanno nella stessa cartella.
- Crash UI: lanciare `python app/main.py` da terminale per il traceback completo.

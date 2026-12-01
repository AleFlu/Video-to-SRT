# Dialoghi e personaggi — piano

Obiettivo: nei video con più persone l'app sa **chi parla** e lo usa per impaginare i
sottotitoli come chiede la guida Netflix italiana, e per mostrarlo e correggerlo nell'editor.

## Cosa cambia per chi usa l'app

- **Home**: nuova scelta «Persone che parlano»: *Una sola* (come oggi, predefinito) ·
  *Riconosci da solo* · *2 · 3 · 4 · 5 · 6* (se si sa quante sono, il risultato è migliore).
- **Sottotitoli**: due persone non finiscono mai nello stesso sottotitolo come se fosse una
  frase sola. Uno scambio rapido diventa un dialogo:
  ```
  - Arrivi?
  - Tra un minuto.
  ```
- **Editor**: nella tabella ogni sottotitolo mostra chi parla («Nico», «Nico / Ema») prima
  del testo — un'etichetta e non un colore, perché il tema è in bianco e nero; nell'Inspector
  si cambia chi parla e si danno i nomi. Unire due persone crea un dialogo, dividere un
  dialogo lo separa nelle due battute. Ogni modifica si annulla con ⌘Z.

## Regole (guida Netflix italiana, verificate sul testo della guida)

- Dialogo: «trattino seguito da spazio» su **entrambe** le righe, una persona per riga.
- Ogni riga di un dialogo è una frase completa: non continua nel sottotitolo prima o dopo.
- Restano 42 caratteri per riga, 2 righe, 17 CPS, 5/6 s – 7 s, pausa di 2 fotogrammi.

## Architettura astratta

```
audio 16 kHz ──diarizzazione──▶ turni (inizio, fine, voce)
segmenti Whisper ──parole──▶ parole con tempi
parole + turni ──assegnazione──▶ parole con voce (massima sovrapposizione col turno)
parole con voce ──impaginazione──▶ cambio di voce = taglio obbligato
                 ──dialoghi──────▶ due battute brevi e complete → un sottotitolo "- …\n- …"
                 ──tempi─────────▶ come oggi
```

Whisper e diarizzazione restano indipendenti: si incontrano solo nell'assegnazione delle
parole. Se la diarizzazione manca o fallisce, la trascrizione esce come oggi (mai bloccante).

**Diarizzazione**: sherpa-onnx (Apache 2.0, nessun PyTorch), pipeline pyannote:
segmentazione `pyannote-segmentation-3.0` (MIT, 7 MB) → impronta della voce
`3dspeaker campplus voxceleb` (Apache 2.0, 30 MB) → raggruppamento (numero di persone dato,
oppure soglia). I modelli sono inclusi nell'app: niente download a runtime.

**Quando due battute diventano un dialogo** (solo formato Film; nei reel c'è una riga sola):
- persone diverse, la prima battuta e la seconda sono ciascuna un turno intero;
- ognuna sta in una riga con il trattino (≤ 42 caratteri compreso "- ");
- pausa tra le due ≤ 1 s, durata complessiva ≤ 7 s;
- almeno una delle due da sola sarebbe troppo breve da leggere (< 1,5 s di parlato o oltre
  i 17 CPS): se tutte e due reggono da sole, restano due sottotitoli (sincronia migliore).

## Implementazione

| Dove | Cosa |
|---|---|
| `core/subtitle_layout.py` | `Word.speaker`; taglio obbligato al cambio di voce; `make_dialogues`; `"speakers"` nei dict dei sottotitoli |
| `core/diarization.py` (nuovo) | `Turn`, `assign_speakers(parole, turni)`, `diarize(audio, persone, cartella modelli, annulla, avanzamento)` con sherpa-onnx importato solo lì |
| `core/subtitle_model.py` | `Subtitle.speakers: tuple` (una voce, o due per un dialogo); `SubtitleProject.speaker_names` |
| `core/v2srt_io.py` | salva/legge voci e nomi; campi facoltativi, versione 1 invariata (le versioni vecchie li ignorano) |
| `core/transcription_config.py` | `speakers`: "off" · "auto" · "2"…"6" (predefinito "off") |
| `engine.py` | audio decodificato una volta sola; con `speakers` attivo diarizza (avanzamento 90–97 %) e passa i turni all'impaginazione |
| `core/undo_commands.py` | `SetSpeakersCommand`; dividi/unisci conservano le voci (unire due persone = dialogo) |
| `ui/home_widget.py` | scelta «Persone che parlano» |
| `ui/subtitle_table_model.py`, `ui/subtitle_timeline.py`, `ui/inspector_widget.py` | colore per persona, scelta di chi parla, nomi |
| `tools/scarica_modelli_voci.py` | scarica i due modelli in `_build_speakers/` con controllo SHA-256 |
| `tools/diarizza_prova.py` | prova: chi parla e quando su una clip, da controllare a orecchio |
| `packaging/` | sherpa-onnx e modelli nel bundle (mac arm64/Intel, Windows); l'autotest prova la diarizzazione |

## Fasi

0. **Prova di fattibilità** — sherpa-onnx nel venv, modelli, `tools/diarizza_prova.py` su
   «nico ed ema» e «v6». Si va avanti con la parte motore solo se i turni tornano a orecchio.
1. **Dati e impaginazione** (senza modelli): voci nelle parole e nei sottotitoli, tagli,
   dialoghi, salvataggio. Test con turni finti.
2. **Motore**: diarizzazione, assegnazione, configurazione, modelli.
3. **Editor e Home**.
4. **Build e verifica**: build macOS con autotest, benchmark (a voci spente il testo deve
   restare identico), prova sulle clip reali.

## Fuori da questo giro

Nomi nell'esportazione (VTT `<v Nome>`, TXT «Nome: …»), tasti 1–9 per assegnare la persona,
cambi d'inquadratura, corsivo, numeri in lettere, traduzione.

## Rischi

- Audio rumoroso o voci simili: la diarizzazione sbaglia → per questo l'editor deve
  permettere di correggere in fretta, e il predefinito resta «Una sola».
- Parlato sovrapposto: una parola va a una sola voce (quella con più sovrapposizione).
- Bundle: sherpa-onnx porta la sua libreria onnxruntime accanto a quella di
  faster-whisper → da controllare con `check_bundle.py` e con l'autotest.

## Stato (1/12/2026)

Fasi 0–4 fatte: app compilata con l'autotest «voci», CI verde, a voci spente testo identico.

Prova sulle clip (soglia automatica 0,5, audio originale), verificata a orecchio:

| Clip | Voci trovate | Verifica |
|---|---|---|
| matteo scpt final | 1 | giusto: parla solo lui |
| nico ed ema | 2, cambio a 25 s | giusto, ultima frase compresa |
| v6 | 5 | plausibile: molte persone e molto rumore |
| Cappato reels_4 | 2 | giusto il numero; chi fa le domande ci parla sopra e le voci si scambiano in più punti (la prima domanda resta con chi risponde) |

Con l'audio ripulito per Whisper le voci cambiavano (Cappato: 1 sola): per questo la
diarizzazione usa l'audio originale. La soglia 0,5 resta.

Cappato ha mostrato i tagli prodotti dagli errori della diarizzazione («se devi» da solo
per 0,01 s, «…è la» / «democrazia…»): `smooth_speakers` assorbe i tratti di voce
brevissimi a metà frase e sposta i cambi di voce sulla pausa o sulla punteggiatura più
vicina. Le battute brevi ma complete («Arrivi?» tra due pause) restano.

Non fatto: colore delle voci sulla forma d'onda, nomi nell'esportazione, tasti 1–9; un
modello d'impronta diverso per il parlato sovrapposto (da provare se servirà).

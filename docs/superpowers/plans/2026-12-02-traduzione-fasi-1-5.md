# Traduzione — fasi 1–5 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Con un clic su "Avvia trascrizione" un video in un'altra lingua esce con i
sottotitoli in italiano, tradotti sul computer da Gemma 4 E4B, con i tempi della
trascrizione originale. La traduzione riparte dopo un crash e l'originale si vede
nell'editor.

**Architecture:**
- `core/translation.py` resta il nucleo senza UI (prompt, blocchi, controlli).
- Accanto ci sono quattro moduli:
  - il motore llama.cpp (`core/translator.py`);
  - il catalogo, il download e la scelta del file del modello
    (`core/translation_models.py`);
  - la cache su disco (`core/translation_cache.py`);
  - l'orchestrazione per formato (`core/translate_project.py`): sottotitolo per
    sottotitolo nei film, frase intera ridivisa nei reel.
- Un `TranslationWorker` (QThread) la fa girare.
- `ProjectWidget` la lega alla trascrizione, `ProgressWidget` la mostra come fase in più,
  l'editor aggiunge "Mostra originale" e "Traduci in italiano".

**Tech Stack:** Python 3.9+ (sintassi compatibile), PySide6, faster-whisper, `llama-cpp-python`
0.3.38 facoltativo (Metal su macOS ARM), `huggingface_hub`, pytest con UI offscreen.

**Spec:** `docs/superpowers/specs/2026-12-01-traduzione-design.md`. Valori misurati in
`docs/plans/traduzione-fase0-risultati.md` ("Decisione finale" e "Prompt di mezzo").

## Global Constraints

- **Regole di `CLAUDE.md`:**
  - `core/` non importa da `ui/`;
  - niente `sys.platform` fuori da `platform_support.py`;
  - niente `print()` in `app/`;
  - colori solo dai token di `ui/theme.py`;
  - `from __future__ import annotations` in ogni modulo;
  - docstring e commenti in italiano, nomi in inglese;
  - ogni modifica ai sottotitoli passa dal `QUndoStack`.
- **Dipendenza facoltativa e mai bloccante:** senza `llama-cpp-python`, senza modello, con
  l'annullamento o con un errore si ottiene **comunque il progetto trascritto**.
- **I tempi non cambiano mai nei film:** ogni sottotitolo tradotto eredita `start`/`end`
  del suo originale, senza fondere né dividere.
- **Nei reel e nel Dinamico** inizio e fine di ogni frase restano quelli dell'audio; dentro
  la frase i tagli li rifà `core.subtitle_layout`.
- **Download:**
  - il modello non si scarica mai allo splash e mai senza la conferma al clic su "Avvia";
  - si può scegliere un file `.gguf`;
  - prima del download si controlla lo spazio libero.
- **Modello:**
  - repository `ggml-org/gemma-4-E4B-it-GGUF`, file `gemma-4-E4B-it-Q4_0.gguf`,
    4 590 000 000 byte, licenza Apache 2.0;
  - formato dei turni `"<|turn>user\n{prompt}<turn|>\n<|turn>model\n"`;
  - `n_gpu_layers=-1`, `n_ctx=4096`, `temperature=0`, `max_tokens=1024`.
- **Traduzione:** blocchi da 25 sottotitoli, contesto delle ultime 10 righe tradotte;
  velocità di partenza 1,7 s per sottotitolo, chiave
  `progress/translate_secs_per_cue/gemma-4-E4B-it-Q4_0`.
- **Prompt:** le tre regole "via di mezzo" e il prompt per accorciare, parola per parola
  dai risultati della fase 0.
- **Lingua di arrivo:** è un parametro (`target_lang`), mai `"it"` fisso nel codice di
  `core/`. Fanno eccezione i predefiniti e le etichette della UI ("Traduci in italiano").
- **Test:** CI senza motori di inferenza. Nessun test usa llama o Whisper veri: motore
  finto (`FakeTranslator`), worker finti con tutti i segnali.
- **Comandi:** dalla root del worktree.
  - Test: `QT_QPA_PLATFORM=offscreen ../../../.venv/bin/python -m pytest -q <file>`
  - Lint: `../../../.venv/bin/ruff check app tools`
- **Preferenze:** non toccare le preferenze reali dell'utente. I test usano le QSettings
  isolate di `conftest.py`.

## Review Focus

1. **Annullare o avere un errore durante la traduzione:** il progetto si apre trascritto,
   con un avviso. Niente progetto vuoto, niente thread vivo, e l'autosave contiene la
   trascrizione (Task 9).
2. **Lingua rilevata uguale a quella dei sottotitoli con "Automatica"** (video italiano):
   niente traduzione, niente richiesta di download dopo la trascrizione, risultato
   identico a oggi (Task 9).
3. **Riprendere dopo un crash:** "Traduci in italiano" su un progetto con metà delle voci
   in cache chiede al modello solo le altre. Se un originale è stato modificato, quella
   voce si ritraduce (Task 3 e Task 6).
4. **Un SRT importato senza lingua**, o un progetto già tradotto, a cui si chiede di nuovo
   la traduzione: la traduzione parte da `source_text`, non dall'italiano, e un solo
   annullamento torna indietro (Task 10).
5. **Reel con una frase lunghissima senza punteggiatura** (parlato continuo di 40 s): la
   frase si chiude al massimo a 6 sottotitoli o 200 caratteri. Nessun sottotitolo
   ridiviso esce dall'intervallo della frase (Task 5).

---

### Task 1: Prompt "via di mezzo", condensazione a blocchi e dialoghi

**Files:**
- Modify: `app/core/translation.py`
- Test: `app/tests/test_translation.py`

**Interfaces:**
- Consumes: `char_budget`, `parse_numbered`, `translate_cues` di oggi.
- Produces:
  - `STYLE_RULES: Tuple[str, ...]`: le tre regole del prompt di mezzo, inserite da
    `build_prompt` prima di "- Output only the numbered lines.";
  - `CONDENSE_TOLERANCE = 1.10`;
  - `build_condense_block_prompt(sources: Sequence[str], translations: Sequence[str], budgets: Sequence[int], target_lang: str) -> str`;
  - `translate_cues(...)`, stessa firma di oggi: i dialoghi `"- a\n- b"` vanno al modello
    come due voci e si ricompongono con `subtitle_layout.dialogue_text`;
  - `TranslationStats.condense_requests` conta le **richieste**, non le righe.

- [ ] **Step 1: Write the failing tests**

```python
def test_prompt_has_middle_way_rules():
    p = build_prompt(["Hi."], [40], "en", "it")
    assert "never censor words with asterisks" in p
    assert "Characters who know each other use informal 'tu'." in p
    assert p.index("informal 'tu'") < p.index("- Output only the numbered lines.")

def test_long_lines_are_condensed_in_one_numbered_request():
    calls = []
    def complete(prompt):
        calls.append(prompt)
        if prompt.startswith("Translate"):
            return "1. " + "x" * 30 + "\n2. corto\n3. " + "y" * 30
        return "1. xx\n2. yy"                      # due righe, nell'ordine chiesto
    lines, stats = translate_cues(["a", "b", "c"], [20, 20, 20], complete,
                                  source_lang="en", target_lang="it")
    assert lines == ["xx", "corto", "yy"] and stats.condense_requests == 1
    assert len(calls) == 2

def test_line_within_tolerance_is_not_condensed():
    lines, stats = translate_cues(["a"], [20], lambda p: "1. " + "x" * 22,
                                  source_lang="en", target_lang="it")
    assert lines == ["x" * 22] and stats.condense_requests == 0   # 22 ≤ 20 × 1,10

def test_dialogue_goes_as_two_items_and_comes_back_as_dialogue():
    seen = []
    def complete(prompt):
        seen.append(prompt)
        return "1. - Ciao.\n2. - Ehi."
    lines, _ = translate_cues(["- Hi.\n- Hey."], [84], complete,
                              source_lang="en", target_lang="it")
    assert "1. [max 42] Hi." in seen[0] and "2. [max 42] Hey." in seen[0]
    assert lines == ["- Ciao.\n- Ehi."]
```

- [ ] **Step 2: Run them to verify they fail**

Run: `QT_QPA_PLATFORM=offscreen ../../../.venv/bin/python -m pytest -q app/tests/test_translation.py`
Expected: FAIL on the 4 new tests (missing rules, `condense_requests == 3`, no dialogue split).

- [ ] **Step 3: Implement**
- **`build_prompt`:** aggiunge `STYLE_RULES`, con il testo esatto della sezione "Prompt di
  mezzo" dei risultati.
- **`build_condense_prompt`:** diventa la versione a blocchi
  `build_condense_block_prompt`. Prima riga:
  `"Shorten these {N} {Target} subtitles, each to the character limit in brackets, keeping the meaning and the tone of the original."`
  Poi per ogni riga `"{i}. [max {b}] {traduzione}"` e `"   Original: {originale}"`, e in
  fondo `"Return exactly {N} numbered lines. Output only the numbered lines."`.
- **Lettura della risposta:** si legge con `parse_numbered`. Se il numero di righe non
  torna, si tengono le traduzioni lunghe senza ritentare e contano in `over_budget`.
- **Quando accorciare:** solo le righe con `len > budget * CONDENSE_TOLERANCE`. Una riga
  condensata si tiene solo se è più corta.
- **Dialoghi:** un sottotitolo con `is_dialogue(text)` si espande in due voci, ognuna con
  limite `max(1, budget // 2)`. Il limite per riga del formato non arriva fin qui, quindi
  si usa la metà. La firma non cambia. La traduzione si ricompone con `dialogue_text`. Il
  test sopra usa 84 // 2 = 42.
- **Ruling:** niente etichetta "Persona N:" davanti alle battute. Il design la prevedeva,
  ma la fase 0 non ne ha mostrato il bisogno e allunga il prompt. Se serve, è una riga in
  `build_prompt`.

- [ ] **Step 4: Run the tests**

Run: `QT_QPA_PLATFORM=offscreen ../../../.venv/bin/python -m pytest -q app/tests/test_translation.py app/tests/test_traduzione_prova.py`
Expected: all pass (aggiorna i test di oggi che contavano una richiesta per riga).

- [ ] **Step 5: Misura**
- Rifare `tools/traduzione_prova.py` su `~/Downloads/fleurs_en/clip` con Gemma 4 (la
  trascrizione è in cache, circa 7 minuti), in background.
- Aggiungere ai risultati della fase 0 chrF, sottotitoli al secondo e richieste di
  condensazione.
- **Atteso:** chrF ≥ 48 e almeno 0,6 sottotitoli al secondo.
- Se più lento o peggiore, ledger Ruling e si tiene comunque. La misura aggiorna la
  velocità di partenza in `core/translation_models.py` (Task 2).

- [ ] **Step 6: Commit**

```bash
git add app/core/translation.py app/tests/test_translation.py docs/plans/traduzione-fase0-risultati.md
git commit -m "Traduzione: prompt di mezzo, condensazione a blocchi e dialoghi"
```

---

### Task 2: Motore llama.cpp e modello (catalogo, file, download)

**Files:**
- Create: `app/core/translation_models.py`, `app/core/translator.py`
- Test: `app/tests/test_translation_models.py`, `app/tests/test_translator.py`

**Interfaces:**
- Consumes: `whisper_models.hub_cache_dir()`.
- Produces:
  - **in `translation_models.py`:**
    - `MODEL = {"key": "gemma-4-E4B-it-Q4_0", "repo": "ggml-org/gemma-4-E4B-it-GGUF", "file": "gemma-4-E4B-it-Q4_0.gguf", "bytes": 4_590_000_000, "license": "Apache 2.0", "secs_per_cue": 1.7}`;
    - `llama_unavailable_reason() -> str`: `""` se `import llama_cpp` riesce,
      altrimenti `"llama-cpp-python non installato"`;
    - `cached_path() -> Optional[Path]`: il file in
      `hub_cache_dir()/models--ggml-org--gemma-4-E4B-it-GGUF/snapshots/*/` se esiste;
    - `resolve_model(custom_path: str = "") -> Optional[Path]`: prima `custom_path`, se è
      un `.gguf` esistente, poi `cached_path()`;
    - `free_bytes(path: Path) -> int`;
    - `enough_space(path: Path) -> bool`, vero se libero ≥ `MODEL["bytes"] * 1.1`;
    - `download(on_status, on_progress, cancel_event) -> Path`: stessa forma di
      `whisper_models.download`. Usa `hf_hub_download(repo, file)` in un thread e
      l'avanzamento dai byte in `blobs/`. Per un errore `RuntimeError` in italiano, per
      l'annullamento `DownloadCancelled`, la stessa classe di `whisper_models`;
  - **in `translator.py`:**
    - `class Translator(Protocol)`, con `complete(prompt: str) -> str` e `close() -> None`;
    - `class LlamaTranslator`: `__init__(path: Path)` carica il modello, `complete` applica
      `gemma4_turn`, `close()` lo libera con `del` e `gc.collect()`;
    - `gemma4_turn(prompt: str) -> str`;
    - `class FakeTranslator`: risponde con una funzione data, per i test.

- [ ] **Step 1: Write the failing tests**

```python
def test_resolve_prefers_existing_custom_gguf(tmp_path, monkeypatch):
    f = tmp_path / "mio.gguf"; f.write_bytes(b"x")
    assert resolve_model(str(f)) == f
    monkeypatch.setattr(tm, "cached_path", lambda: None)
    assert resolve_model(str(tmp_path / "manca.gguf")) is None
    assert resolve_model(str(tmp_path)) is None              # cartella, non file

def test_cached_path_reads_hub_snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    snap = tmp_path / "models--ggml-org--gemma-4-E4B-it-GGUF" / "snapshots" / "abc"
    snap.mkdir(parents=True); (snap / "gemma-4-E4B-it-Q4_0.gguf").write_bytes(b"x")
    assert cached_path() == snap / "gemma-4-E4B-it-Q4_0.gguf"

def test_enough_space_uses_ten_percent_margin(monkeypatch, tmp_path):
    monkeypatch.setattr(tm, "free_bytes", lambda p: int(4_590_000_000 * 1.05))
    assert not enough_space(tmp_path)

def test_unavailable_reason_without_llama(monkeypatch):
    monkeypatch.setitem(sys.modules, "llama_cpp", None)
    assert llama_unavailable_reason() == "llama-cpp-python non installato"

def test_gemma4_turn_format():
    assert gemma4_turn("ciao") == "<|turn>user\nciao<turn|>\n<|turn>model\n"
```

- [ ] **Step 2: Run, verify FAIL** (moduli mancanti).
- [ ] **Step 3: Implement** le due API qui sopra.
  - `tools/traduzione_prova.py` passa a usare `core.translator.gemma4_turn` e
    `LlamaTranslator`; il suo `gemma_turn` resta per i modelli Gemma 3.
  - `LlamaTranslator` non ha test in CI: si prova a mano nel Task 9, Step 6.
- [ ] **Step 4: Run** `... pytest -q app/tests/test_translation_models.py app/tests/test_translator.py app/tests/test_traduzione_prova.py`. Expected: PASS.
- [ ] **Step 5: Commit** `"Traduzione: modello Gemma 4, file .gguf, download e motore llama.cpp"`.

---

### Task 3: Cache delle traduzioni su disco

**Files:**
- Create: `app/core/translation_cache.py`
- Test: `app/tests/test_translation_cache.py`

**Interfaces:**
- Produces: `class TranslationCache`:
  - `__init__(folder: Path, model: str, target_lang: str)`;
  - `get(source: str, budget: int) -> Optional[str]`;
  - `put_many(items: Iterable[Tuple[str, int, str]]) -> None`;
  - `prune(max_age_days: int = 30, now: Optional[float] = None) -> None`.
- **Dove sta:** un file JSON per coppia modello e lingua,
  `folder/<model>__<target>.json`, `{chiave: [traduzione, timestamp]}`.
- **Chiave:** `sha1(_flat(source) + "\0" + str(budget))`.
- **Scrittura:** atomica (`.tmp` poi `os.replace`). Un file illeggibile vale come cache
  vuota, con un log di avviso.
- **Cartella dell'app:** `platform_support.app_cache_dir() / "translations"`, passata dal
  chiamante; `core/` non la calcola.

- [ ] **Step 1: Write the failing tests**

```python
def test_roundtrip_and_key_includes_budget(tmp_path):
    c = TranslationCache(tmp_path, "m", "it")
    c.put_many([("Hello  there.", 40, "Ciao.")])
    c2 = TranslationCache(tmp_path, "m", "it")            # rilettura dal disco
    assert c2.get("Hello there.", 40) == "Ciao." and c2.get("Hello there.", 32) is None
    assert TranslationCache(tmp_path, "m", "fr").get("Hello there.", 40) is None

def test_prune_drops_entries_older_than_30_days(tmp_path):
    c = TranslationCache(tmp_path, "m", "it")
    c.put_many([("a", 1, "x")])
    c.prune(now=time.time() + 31 * 86400)
    assert TranslationCache(tmp_path, "m", "it").get("a", 1) is None

def test_corrupt_file_is_empty_cache(tmp_path):
    (tmp_path / "m__it.json").write_text("{rotto", encoding="utf-8")
    assert TranslationCache(tmp_path, "m", "it").get("a", 1) is None
```

- [ ] **Step 2: Run, verify FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run, verify PASS.**
- [ ] **Step 5: Commit** `"Traduzione: cache su disco per riprendere"`.

---

### Task 4: Campi nuovi in sottotitolo, progetto e `.v2srt`; dividi e unisci

**Files:**
- Modify: `app/core/subtitle_model.py`, `app/core/v2srt_io.py`, `app/core/undo_commands.py`
- Test: `app/tests/test_subtitle_model.py`, `app/tests/test_v2srt_io.py`, `app/tests/test_undo_commands.py`. Se i file hanno nomi diversi, aggiungere i test a quelli esistenti.

**Interfaces:**
- Produces:
  - **`Subtitle`** ha tre campi nuovi: `source_text: str = ""`,
    `source_words: Tuple[WordTiming, ...] = ()`, `source_uncertain: Tuple[str, ...] = ()`.
    Si leggono e si scrivono in `to_dict`/`from_dict` solo se non vuoti.
  - **`translated(sub: Subtitle, text: str) -> Subtitle`**, in `subtitle_model.py`:
    - copia di `sub` con `text` uguale alla traduzione;
    - `source_text` = `sub.source_text or sub.text`;
    - `source_words` = `sub.source_words or sub.words`;
    - `source_uncertain` = `sub.source_uncertain or sub.uncertain`;
    - `asr_text=""`, `uncertain=()`, `words=()`;
    - tempi e voci invariati.
  - **`SubtitleProject`** ha tre campi nuovi: `source_language: str = ""`,
    `target_language: str = ""`, `translation_model: str = ""`.
    - Si salvano e si leggono in `.v2srt` come `subtitle_format`; un file vecchio li legge
      vuoti.
    - `clear()` li azzera.
    - `is_translated()` vale True se c'è un `source_text`.
- **Dividi e unisci:**
  - `SplitSubtitleCommand`: la prima metà tiene `source_text`, `source_words` e
    `source_uncertain` interi, la seconda li ha vuoti, anche nei dialoghi.
  - `MergeWithNextCommand`: concatena `source_text` con uno spazio e unisce
    `source_words` e `source_uncertain` come fa oggi con `words` e `uncertain`.

- [ ] **Step 1: Write the failing tests**

```python
def test_translated_moves_asr_fields_to_source():
    s = Subtitle(1.0, 2.0, "Hello there.", asr_text="Hello there.", uncertain=("there",),
                 words=((1.0, 1.4, "Hello"), (1.5, 2.0, "there.")), speakers=("1",))
    t = translated(s, "Ciao a tutti.")
    assert (t.start, t.end, t.speakers) == (1.0, 2.0, ("1",))
    assert t.text == "Ciao a tutti." and t.asr_text == "" and t.words == () and t.uncertain == ()
    assert t.source_text == "Hello there." and t.source_words == s.words
    assert translated(t, "Salve.").source_text == "Hello there."     # ritradurre parte dall'originale

def test_v2srt_roundtrip_translation_fields(tmp_path):
    p = SubtitleProject(subtitles=[translated(Subtitle(0, 1, "Hi."), "Ciao.")],
                        source_language="en", target_language="it",
                        translation_model="gemma-4-E4B-it-Q4_0")
    save_project(p, str(tmp_path / "a.v2srt"))
    q, _ = load_project(str(tmp_path / "a.v2srt"))
    assert (q.source_language, q.target_language, q.translation_model) == \
        ("en", "it", "gemma-4-E4B-it-Q4_0")
    assert q.subtitles[0].source_text == "Hi." and q.is_translated()

def test_split_keeps_source_on_first_half(model_with):      # fixture di test_undo_commands
    ...  # dividere "Ciao a tutti" (source "Hello everyone"): prima metà source intero,
         # seconda source_text == ""; undo ripristina l'originale

def test_merge_joins_source_text(model_with):
    ...  # unire source "Hello" + "there." → "Hello there."
```

Ai due test con `...` vanno date asserzioni concrete, seguendo la fixture e lo stile di
`test_undo_commands.py`.

- [ ] **Step 2: Run, verify FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** i tre file di test più tutta la suite. Expected: PASS (i progetti senza campi nuovi sono identici a prima).
- [ ] **Step 5: Commit** `"Sottotitoli: testo originale e lingue del progetto tradotto"`.

---

### Task 5: Reel e Dinamico: frasi intere ridivise

**Files:**
- Create: `app/core/translation_reflow.py`
- Test: `app/tests/test_translation_reflow.py`

**Interfaces:**
- Consumes: `subtitle_layout.Word`, `segment`, `time_subtitles`, `wrap_lines`, `LayoutRules`.
- Produces:
  - `MAX_SENTENCE_CUES = 6`, `MAX_SENTENCE_CHARS = 200`, `SENTENCE_PAUSE_S = 0.7`;
  - `group_sentences(subs: Sequence[Subtitle]) -> List[Tuple[int, int]]`: intervalli
    `[i, j)` di sottotitoli consecutivi. Un gruppo si chiude:
    - dopo un sottotitolo che finisce con `. ! ? …`, anche se seguiti da virgolette o
      parentesi di chiusura;
    - se la pausa prima del successivo supera `SENTENCE_PAUSE_S`;
    - se le voci cambiano;
    - se si arriva a `MAX_SENTENCE_CUES` sottotitoli o a `MAX_SENTENCE_CHARS` caratteri.
  - `reflow(sources: Sequence[Subtitle], text: str, rules: LayoutRules) -> List[Subtitle]`.
    Prende il testo tradotto di una frase e lo ridivide dentro
    `[sources[0].start, sources[-1].end]`:
    - parole sintetiche `Word(" "+tok, a, b)`, con i tempi in proporzione ai caratteri
      (spazi compresi) sull'intervallo;
    - poi `segment(words, set(), rules)` e `time_subtitles(..., audio_end=fine frase)`;
    - inizio e fine di ogni sottotitolo restano dentro l'intervallo;
    - testo con `wrap_lines(text, rules)`;
    - `words=()`, così `word_timing.word_spans` stima in proporzione;
    - `speakers` del primo originale;
    - `source_text`/`source_words`/`source_uncertain` presi dal sottotitolo originale col
      punto medio più vicino a quello del nuovo, come farebbe `translated`.

- [ ] **Step 1: Write the failing tests**

```python
REEL = ReadabilityLimits().with_format("reel").layout_rules()
DYN = ReadabilityLimits().with_format("dinamico").layout_rules()

def _cue(a, b, t, sp=()):
    return Subtitle(a, b, t, speakers=sp)

def test_group_closes_on_punctuation_pause_speaker_and_cap():
    subs = [_cue(0, 1, "the slow"), _cue(1, 2, "channels."), _cue(2, 3, "Then"),
            _cue(4, 5, "after a pause"), _cue(5, 6, "x", ("2",))]
    assert group_sentences(subs) == [(0, 2), (2, 3), (3, 4), (4, 5)]
    long = [_cue(i, i + 1, "word") for i in range(10)]
    assert group_sentences(long) == [(0, 6), (6, 10)]

def test_reflow_stays_inside_the_sentence_and_respects_reel_rules():
    src = [_cue(10.0, 11.0, "the slow"), _cue(11.0, 12.5, "channels of communication")]
    out = reflow(src, "i lenti canali di comunicazione", REEL)
    assert out[0].start >= 10.0 and out[-1].end <= 12.5
    assert all(len(s.text) <= 32 and "\n" not in s.text for s in out)
    assert " ".join(s.text for s in out) == "i lenti canali di comunicazione"
    assert all(s.words == () and s.source_text for s in out)

def test_reflow_dynamic_makes_short_blocks():
    src = [_cue(0.0, 3.0, "we are going to the beach today")]
    out = reflow(src, "oggi andiamo al mare tutti insieme", DYN)
    assert len(out) >= 2 and all(len(s.text.split()) <= 3 for s in out)
```

- [ ] **Step 2: Run, verify FAIL.**
- [ ] **Step 3: Implement.**
  - Se `time_subtitles` allunga un sottotitolo oltre la fine della frase, lo si accorcia
    alla fine della frase.
  - Il primo comincia esattamente a `sources[0].start`.
- [ ] **Step 4: Run, verify PASS.**
- [ ] **Step 5: Commit** `"Traduzione nei reel: frasi intere ridivise nei loro tempi"`.

---

### Task 6: Traduzione di un progetto (formato, cache, avanzamento) e worker

**Files:**
- Create: `app/core/translate_project.py`, `app/core/translation_worker.py`
- Test: `app/tests/test_translate_project.py`, `app/tests/test_translation_worker.py`

**Interfaces:**
- Consumes:
  - `translate_cues` (Task 1);
  - `Translator`/`FakeTranslator` (Task 2);
  - `TranslationCache` (Task 3);
  - `translated`, `SubtitleProject` (Task 4);
  - `group_sentences`, `reflow` (Task 5);
  - `ReadabilityLimits.with_format(fmt)`.
- Produces:
  - `translate_subtitles(subs: Sequence[Subtitle], translator: Translator, *, subtitle_format: str, source_lang: str, target_lang: str, cache: Optional[TranslationCache], glossary: Sequence[str] = (), on_progress: Optional[Callable[[int, int], None]] = None, on_text: Optional[Callable[[str], None]] = None, cancel_event: Optional[threading.Event] = None) -> List[Subtitle]`:
    - **Unità:** il testo da tradurre è `sub.source_text or sub.text`. Nei film un'unità è
      un sottotitolo, con il suo `char_budget`. Nei formati `reel` e `dinamico` un'unità è
      una frase di `group_sentences`, con limite pari alla somma dei limiti dei suoi
      sottotitoli.
    - **Cache:** le unità già in cache non vanno al modello. Ogni blocco tradotto va in
      cache subito, tramite `on_block`.
    - **Annullamento:** `cancel_event` si controlla tra un blocco e l'altro e solleva
      `TranslationCancelled`.
    - **Avanzamento:** `on_progress(fatte, totale)` conta le unità; `on_text` riceve ogni
      riga tradotta.
  - `class TranslationCancelled(Exception)`.
  - `class TranslationWorker(QObject)`:
    - segnali `status(str)`, `progress(float)`, `text(str)`, `finished(list)`,
      `failed(str)`, `cancelled()`;
    - `__init__(subs, *, model_path: Path, subtitle_format, source_lang, target_lang, glossary, cache_dir: Path, translator_factory=LlamaTranslator)`;
    - `run()` crea il traduttore, chiama `translate_subtitles` e lo chiude sempre in
      `finally`;
    - `request_cancel()`.
  - `translate_cues` riceve un parametro `on_lines: Optional[Callable[[int, List[str]], None]]`
    (indice del primo e righe) chiamato a ogni blocco. Serve a mettere in cache senza
    aspettare la fine.

- [ ] **Step 1: Write the failing tests**

```python
def echo(prompt):            # traduttore finto: "it:" davanti a ogni riga numerata
    out = []
    for line in prompt.split("Subtitles:\n", 1)[1].splitlines():
        n, rest = line.split(". ", 1)
        out.append(f"{n}. it:{rest.split('] ', 1)[1]}")
    return "\n".join(out)

def test_film_keeps_every_cue_and_its_times(tmp_path):
    subs = [Subtitle(0, 1, "Hi."), Subtitle(1.5, 3, "Bye.")]
    out = translate_subtitles(subs, FakeTranslator(echo), subtitle_format="film",
                              source_lang="en", target_lang="it", cache=None)
    assert [(s.start, s.end, s.text, s.source_text) for s in out] == \
        [(0, 1, "it:Hi.", "Hi."), (1.5, 3, "it:Bye.", "Bye.")]

def test_resume_asks_only_missing_units(tmp_path):
    cache = TranslationCache(tmp_path, "m", "it")
    subs = [Subtitle(0, 1, "Hi."), Subtitle(1.5, 3, "Bye.")]
    cache.put_many([("Hi.", char_budget(1.0, ReadabilityLimits()), "Ciao.")])
    prompts = []
    fake = FakeTranslator(lambda p: (prompts.append(p), echo(p))[1])
    out = translate_subtitles(subs, fake, subtitle_format="film", source_lang="en",
                              target_lang="it", cache=cache)
    assert out[0].text == "Ciao." and out[1].text == "it:Bye."
    assert len(prompts) == 1 and "Hi." not in prompts[0]

def test_retranslating_starts_from_source_text():
    sub = translated(Subtitle(0, 1, "Hi."), "Ciao.")
    out = translate_subtitles([sub], FakeTranslator(echo), subtitle_format="film",
                              source_lang="en", target_lang="it", cache=None)
    assert out[0].text == "it:Hi." and out[0].source_text == "Hi."

def test_reel_translates_sentences_and_reflows():
    subs = [Subtitle(0, 1, "the slow"), Subtitle(1, 2, "channels.")]
    out = translate_subtitles(subs, FakeTranslator(echo), subtitle_format="reel",
                              source_lang="en", target_lang="it", cache=None)
    assert " ".join(s.text for s in out) == "it:the slow channels."
    assert out[0].start == 0 and out[-1].end <= 2

def test_cancel_between_blocks_raises():
    ev = threading.Event(); ev.set()
    with pytest.raises(TranslationCancelled):
        translate_subtitles([Subtitle(0, 1, "Hi.")], FakeTranslator(echo),
                            subtitle_format="film", source_lang="en", target_lang="it",
                            cache=None, cancel_event=ev)

def test_worker_emits_finished_and_closes_translator(qtbot, tmp_path):
    closed = []
    class F(FakeTranslator):
        def close(self): closed.append(True)
    w = TranslationWorker([Subtitle(0, 1, "Hi.")], model_path=tmp_path / "x.gguf",
                          subtitle_format="film", source_lang="en", target_lang="it",
                          glossary=(), cache_dir=tmp_path,
                          translator_factory=lambda p: F(echo))
    with qtbot.waitSignal(w.finished) as sig:
        w.run()
    assert sig.args[0][0].text == "it:Hi." and closed == [True]
```

- [ ] **Step 2: Run, verify FAIL.**
- [ ] **Step 3: Implement.**
  - `TranslationWorker.run()` chiama `cache.prune()` prima di cominciare: è l'unico punto
    che pulisce la cache.
  - `TranslationWorker.failed` riceve il messaggio dell'eccezione.
  - Se il traduttore non si carica (file corrotto), `failed` porta un testo in italiano:
    "Modello di traduzione non leggibile: …".
- [ ] **Step 4: Run, verify PASS.**
- [ ] **Step 5: Commit** `"Traduzione di un progetto: film, reel, cache, annullamento e worker"`.

---

### Task 7: Lingua rilevata e prompt con "Automatica"

**Files:**
- Modify: `app/engine.py` (`transcribe`, `_transcribe_faster_whisper`, `_transcribe_whisperx`), `app/core/transcription_worker.py`
- Test: `app/tests/test_engine*.py` (quello che oggi prova `_decode_options` e il flusso con modello finto), `app/tests/test_transcription_worker.py`

**Interfaces:**
- Produces:
  - `transcribe(..., on_language: Optional[Callable[[str], None]] = None)`: chiamato una
    volta con il codice della lingua, scelta o rilevata, appena è nota;
  - `TranscriptionWorker.language = Signal(str)`;
  - `engine.release_model() -> None`: svuota `_model_cache` e chiama `gc.collect()`.
- **Con `language is None`**, in `_transcribe_faster_whisper`, prima di `_decode_options`:
  - si chiama `lang, prob, _ = model.detect_language(audio=<primi 30 s di PCM 16 kHz>)`;
  - se `prob >= 0.5` la decodifica usa `language=lang` e `initial_prompt=prompt_for(lang)`,
    come se la lingua fosse stata scelta a mano;
  - altrimenti tutto resta come oggi.
- **WhisperX:** `on_language` riceve la lingua che restituisce.
- **Worker finti:** quelli nei test devono avere anche il segnale `language`. Aggiornarli
  dove servono (`conftest.py` o i singoli test), come per `text` e `audio`.

- [ ] **Step 1: Write the failing tests** (modello finto come nei test del motore di oggi)

```python
def test_auto_detects_then_decodes_with_that_language_prompt(fake_model):
    fake_model.detect_language = lambda audio: ("it", 0.98, [])
    langs = []
    engine.transcribe(clip, language=None, on_language=langs.append, ...)
    assert fake_model.last_params["language"] == "it"
    assert fake_model.last_params["initial_prompt"] == TranscriptionConfig().decoding.prompt_for("it")
    assert langs == ["it"]

def test_auto_low_confidence_keeps_old_behaviour(fake_model):
    fake_model.detect_language = lambda audio: ("it", 0.3, [])
    engine.transcribe(clip, language=None, ...)
    assert fake_model.last_params["language"] is None

def test_worker_emits_language(qtbot, monkeypatch):
    ...  # transcribe finto che chiama on_language("en"): il worker emette language("en")
```

Il nome della fixture va adattato a quella che usano oggi i test del motore. Va scritto
il terzo test in modo concreto.

- [ ] **Step 2: Run, verify FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** i test del motore, del worker e tutta la suite. Expected: PASS.
- [ ] **Step 5: Benchmark**
  - `tools/benchmark.py` su clip FLEURS **italiane**, con "Italiano" e poi con
    "Automatica" (`--confronta`).
  - Atteso: testo identico, o WER entro ±0,2 punti.
  - Se in `~/Downloads` non ci sono clip italiane, chiedere all'utente il permesso di
    scaricarle con `tools/prepara_fleurs.py` (nome, fonte, dimensione). Altrimenti si
    salta la misura, con un Ruling nel registro.
  - Il risultato va nei risultati della fase 0.
- [ ] **Step 6: Commit** `"Motore: con Automatica rileva la lingua e usa il suo prompt"`.

---

### Task 8: Home: due tendine, "Altre impostazioni", lingua di arrivo, stima

**Files:**
- Modify: `app/core/transcription_config.py`, `app/ui/prefs.py`, `app/ui/home_widget.py`
- Test: `app/tests/test_transcription_config.py`, `app/tests/test_prefs.py`, `app/tests/test_home_widget.py` (nomi da adattare a quelli esistenti)

**Interfaces:**
- Produces:
  - `TranscriptionConfig.target_language: str = ""`. Accetta `""` oppure un codice di
    lingua valido, sta nella sezione di base del `.vsrtconfig` e un file vecchio lo legge
    `""`.
  - `TranscriptionConfig.needs_translation(detected: Optional[str]) -> bool`: vale True se
    `target_language` non è vuoto e la lingua (quella scelta oppure `detected`) è nota e
    diversa da `target_language`.
  - `read_config` (preferenze):
    - al primo avvio dà `language="auto"` e `target_language="it"`;
    - con una configurazione salvata senza la chiave `target_language` dà
      `target_language="it"` e tiene la lingua salvata;
    - l'import di un `.vsrtconfig` resta com'è.
  - Home:
    - `lang_combo` (etichetta "Lingua del video", voci Automatica `auto`, Italiano,
      Inglese, Spagnolo, Francese, Tedesco) e `target_combo` (etichetta "Lingua dei
      sottotitoli", voci Italiano `it`, "Come il video" `""`), affiancate nella stessa
      riga;
    - `_more_box`: riquadro "Altre impostazioni" chiudibile, chiuso di default, con dentro
      modello Whisper, glossario e VAD. Lo stato aperto si ricorda in
      `home/more_settings_open`;
    - riga "non disponibile: llama-cpp-python non installato" sotto le lingue quando
      `llama_unavailable_reason()` non è vuoto e le lingue sono diverse;
    - `current_config()` include `target_language`; `apply_config` lo mostra.
  - Stima:
    - con le lingue diverse si aggiungono
      `round(secondi_stimati / 4.8) × secs_per_cue` secondi, con `secs_per_cue` letto da
      `progress/translate_secs_per_cue/<chiave>` (predefinito `MODEL["secs_per_cue"]`);
    - `secondi_stimati` è la durata stimata dalla stessa formula di oggi; si mantiene la
      forma "~ a–b min";
    - funzione pura `translation_minutes(audio_minutes: float, secs_per_cue: float) -> float`
      in `core/translation_models.py`.

- [ ] **Step 1: Write the failing tests**

```python
def test_target_language_roundtrip_and_old_files():
    c = TranscriptionConfig(target_language="it")
    assert TranscriptionConfig.from_json(c.to_json()).target_language == "it"
    old = json.loads(TranscriptionConfig().to_json()); old["transcription"].pop("target_language")
    assert TranscriptionConfig.from_dict(old).target_language == ""

@pytest.mark.parametrize("lang, target, detected, expected", [
    ("en", "it", None, True), ("it", "it", None, False), ("auto", "it", "it", False),
    ("auto", "it", "en", True), ("auto", "it", None, False), ("en", "", None, False),
])
def test_needs_translation(lang, target, detected, expected):
    assert TranscriptionConfig(language=lang, target_language=target) \
        .needs_translation(detected) is expected

def test_prefs_first_run_and_update(settings):            # QSettings isolate di conftest
    c, _ = read_config(settings)
    assert (c.language, c.target_language) == ("auto", "it")
    old = TranscriptionConfig(language="it").to_dict(); old["transcription"].pop("target_language")
    settings.setValue(CONFIG_KEY, json.dumps(old))
    c, _ = read_config(settings)
    assert (c.language, c.target_language) == ("it", "it")

def test_home_two_language_combos_and_collapsed_more(home):
    assert home.lang_combo.itemData(0) == "auto"
    assert [home.target_combo.itemData(i) for i in range(2)] == ["it", ""]
    assert not home._more_box.is_open() and not home.model_combo.isVisible()

def test_home_min_height_not_taller_than_before(home):
    assert home._rows_needed_height() <= BASELINE   # misurato prima della modifica
```

`BASELINE` si misura prima di toccare la Home e si scrive come costante nel test, con un
commento che dice da dove viene.

- [ ] **Step 2: Run, verify FAIL.**
- [ ] **Step 3: Implement.**
  - Nessun testo di spiegazione e nessuna freccia (anti-obiettivo).
  - Il riquadro chiuso mostra solo "▸ Altre impostazioni".
  - `_SettingsRows.refresh_min_height` va richiamato all'apertura e alla chiusura.
- [ ] **Step 4: Run** i test della Home, di `MainWindow._fit_min_height` e tutta la suite. Expected: PASS.
- [ ] **Step 5: Verifica a vista**
  - Lanciare l'app con le QSettings di prova:
    `QT_QPA_PLATFORM=… VIDEOSRT_SETTINGS_ORG=…`, oppure lo stesso isolamento dei test.
    Mai le preferenze vere dell'utente.
  - Screenshot della Home, chiaro e scuro, per controllare l'altezza.
- [ ] **Step 6: Commit** `"Home: lingua del video e dei sottotitoli, altre impostazioni chiuse"`.

---

### Task 9: Flusso Avvia → trascrizione → traduzione

**Files:**
- Modify: `app/ui/project_widget.py`, `app/ui/progress_widget.py`
- Test: `app/tests/test_project_widget*.py`, `app/tests/test_progress_widget.py`

**Interfaces:**
- Consumes:
  - `TranscriptionWorker.language` e `engine.release_model()` (Task 7);
  - `needs_translation`, `target_language` (Task 8);
  - `TranslationWorker` (Task 6);
  - `resolve_model`, `download`, `enough_space`, `MODEL` (Task 2);
  - campi del progetto (Task 4).
- Produces:
  - `ProgressWidget`:
    - `language_detected = Signal(str)`;
    - `start_translation(subs: list, *, model_path: Optional[Path], subtitle_format: str, source_lang: str, target_lang: str, glossary)`,
      con `model_path` None = prima il download;
    - segnali `translation_done(list)`, `translation_cancelled()`,
      `translation_failed(str)`;
    - la fase "Traduzione in italiano" si aggiunge in fondo all'elenco solo quando parte;
    - il riepilogo aggiunge `· en → it`;
    - a fine traduzione si salva la velocità misurata in
      `progress/translate_secs_per_cue/<chiave>`.
  - `ProjectWidget`:
    - `_confirm_translation_download(config) -> bool`: si chiede al clic su "Avvia",
      solo se `target_language` non è vuoto, la lingua non è già uguale e
      `resolve_model(custom)` è None. Il testo segue il design: "serve il modello di
      traduzione" oppure "se il video non è in italiano serve il modello di traduzione",
      con nome, fonte e dimensione. Ha un pulsante "Scegli file .gguf…", che salva il
      percorso in `translation/model_path`, e controlla lo spazio con `enough_space`;
    - `_maybe_translate(segments, source_path, detected) -> bool`, chiamato in
      `_on_transcription_done`. Se `needs_translation`:
      - carica il progetto trascritto;
      - **scrive subito l'autosave**;
      - chiama `engine.release_model()`;
      - fa partire `progress.start_translation`.

      Altrimenti il flusso di oggi è invariato.
    - **Fine della traduzione:** si mettono i sottotitoli tradotti e `source_language`,
      `target_language`, `translation_model`, poi il resto come oggi (risultato, editor,
      autosave).
    - **Annullamento o errore** (anche "llama-cpp-python non installato", download
      rifiutato o fallito): progetto trascritto e un avviso nella barra di stato,
      "Traduzione non fatta: …". Mai un progetto vuoto.

- [ ] **Step 1: Write the failing tests** (worker finti di trascrizione e traduzione, come i test di oggi)

```python
def test_english_video_is_translated_after_transcription(project, fakes):
    fakes.transcription(segments=[{"start": 0, "end": 1, "text": "Hi."}], language="en")
    fakes.translation(lambda subs: [translated(s, "Ciao.") for s in subs])
    project._on_start_requested(str(clip), settings(language="en", target_language="it"))
    fakes.run_all()
    assert [s.text for s in project.project.subtitles] == ["Ciao."]
    assert (project.project.source_language, project.project.target_language) == ("en", "it")

def test_auto_detecting_italian_does_not_translate(project, fakes):
    fakes.transcription(segments=[...], language="it")
    project._on_start_requested(str(clip), settings(language="auto", target_language="it"))
    fakes.run_all()
    assert fakes.translation_started is False and not project.project.is_translated()

def test_cancel_translation_opens_transcribed_project_and_autosave_exists(project, fakes):
    fakes.transcription(segments=[{"start": 0, "end": 1, "text": "Hi."}], language="en")
    fakes.translation_cancels()
    project._on_start_requested(str(clip), settings(language="en", target_language="it"))
    fakes.run_all()
    assert [s.text for s in project.project.subtitles] == ["Hi."]
    assert project.autosave_path().exists()

def test_download_is_asked_at_start_not_after(project, fakes, monkeypatch):
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a) or QMessageBox.No)
    ...  # modello assente: la domanda arriva in _on_start_requested; con No la
         # trascrizione parte lo stesso e il progetto finisce trascritto

def test_progress_shows_translation_phase_and_summary(progress):
    progress.start_translation([...], model_path=Path("m.gguf"), subtitle_format="film",
                               source_lang="en", target_lang="it", glossary=())
    assert progress.phase_names()[-1] == "Traduzione in italiano"
    assert progress.cfg_lbl.text().endswith("en → it")
```

`fakes` è una fixture nuova in `conftest.py`. Sostituisce `TranscriptionWorker` e
`TranslationWorker` con oggetti che hanno tutti i segnali e li emettono a `run_all()`.
`phase_names()` è un'aggiunta per i test, come `phase_states()`. Il quarto test va
scritto con asserzioni concrete.

- [ ] **Step 2: Run, verify FAIL.**
- [ ] **Step 3: Implement.**
  - La traduzione gira nello stesso schema QThread di oggi, con sgancio sicuro
    (`detach_and_stop`) se la scheda si chiude mentre gira.
  - "Interrompi" durante la traduzione chiede conferma come oggi.
- [ ] **Step 4: Run** questi test e tutta la suite. Expected: PASS.
- [ ] **Step 5: Commit** `"Flusso: traduzione dopo la trascrizione, con download, annulla e autosave"`.
- [ ] **Step 6: Prova vera** (a mano, sul Mac dell'utente, con le preferenze vere solo se
  l'utente lo dice):
  - la scena `~/Downloads/scena_pulp/bonnie.mp4`, Automatica → Italiano;
  - il progetto deve uscire tradotto, con i tempi uguali a quelli di oggi;
  - nel registro: durata e memoria di picco (Activity Monitor o
    `footprint -p <pid>`, che misura meglio di `ru_maxrss`).

---

### Task 10: Editor: "Mostra originale", "Traduci in italiano", etichetta `en → it`

**Files:**
- Modify: `app/core/subtitle_table_model.py`, `app/core/undo_commands.py`, `app/core/transcription_config.py` (`project_summary`), `app/ui/subtitle_timeline.py`, `app/ui/project_widget.py`
- Test: `app/tests/test_subtitle_table_model.py`, `app/tests/test_undo_commands.py`, `app/tests/test_subtitle_timeline.py`, `app/tests/test_project_widget*.py`

**Interfaces:**
- Consumes:
  - `Subtitle.source_text`, `SubtitleProject.is_translated()` (Task 4);
  - `TranslationWorker` e `ProgressWidget.start_translation` (Task 6 e Task 9).
- Produces:
  - `COL_SOURCE = 6`: colonna "Originale", sola lettura, testo `source_text`. Le colonne
    esistenti non cambiano indice.
  - `ReplaceSubtitlesCommand(model, new_subs, text="Traduci in italiano")`: un solo
    annullamento, con la lista intera prima e dopo.
  - `project_summary(subtitle_format, speakers, source_lang="", target_lang="")`: aggiunge
    `"en → it"` quando le due lingue ci sono.
  - `SubtitleTimeline`:
    - `act_show_source` (checkable, "Mostra originale"): visibile solo se c'è almeno un
      `source_text` e ricordato in `editor/show_source`; mostra o nasconde `COL_SOURCE`;
    - `act_translate` ("Traduci in italiano"): visibile con sottotitoli presenti e
      progetto non tradotto, oppure tradotto solo in parte. Emette
      `translate_requested()`.
  - `ProjectWidget._on_translate_requested()`:
    - se `source_language` è vuota (SRT importato), chiede la lingua dell'originale con
      un `QInputDialog.getItem` (Automatica, Inglese, Spagnolo, Francese, Tedesco).
      Automatica = `source_lang="auto"` e il prompt dice "from the original language";
    - controlla il modello come nel Task 9;
    - blocca l'editor con la schermata di avanzamento;
    - alla fine fa push di `ReplaceSubtitlesCommand` e aggiorna i campi del progetto.

- [ ] **Step 1: Write the failing tests**

```python
def test_source_column_is_read_only_and_shows_original(table_model):
    table_model.set_subtitles([translated(Subtitle(0, 1, "Hi."), "Ciao.")])
    idx = table_model.index(0, COL_SOURCE)
    assert table_model.data(idx) == "Hi." and not (table_model.flags(idx) & Qt.ItemIsEditable)

def test_replace_subtitles_is_one_undo_step(table_model, stack):
    old = [Subtitle(0, 1, "Hi.")]; table_model.set_subtitles(old)
    stack.push(ReplaceSubtitlesCommand(table_model, [translated(old[0], "Ciao.")]))
    assert table_model.subtitle_at(0).text == "Ciao."
    stack.undo()
    assert table_model.subtitle_at(0).text == "Hi." and stack.count() == 1

def test_project_summary_with_languages():
    assert project_summary("film", "off", "en", "it").endswith("en → it")
    assert project_summary("film", "off") == project_summary("film", "off", "", "")

def test_show_source_toggle_visibility(timeline):
    timeline.load([Subtitle(0, 1, "Ciao.")]); assert not timeline.act_show_source.isVisible()
    timeline.load([translated(Subtitle(0, 1, "Hi."), "Ciao.")]); assert timeline.act_show_source.isVisible()

def test_translate_imported_srt_asks_source_language(project, fakes, monkeypatch):
    ...  # SRT importato → QInputDialog.getItem chiamato; "Inglese" → la traduzione parte con
         # source_lang "en"; alla fine un solo comando nello stack
```

Va adattato a fixture e metodi reali di timeline e tabella (`load`, `set_subtitles`), e
l'ultimo test va scritto con asserzioni concrete.

- [ ] **Step 2: Run, verify FAIL.**
- [ ] **Step 3: Implement.**
  - "Lingua sorgente sconosciuta" (`"auto"`): `build_prompt` scrive
    `"from the original language"` invece del nome.
  - La colonna "Originale" va a capo come il testo e la sua larghezza segue quella del
    testo (lasciato al builder).
- [ ] **Step 4: Run** questi test, `test_shortcuts_audit.py` e tutta la suite. Expected: PASS.
- [ ] **Step 5: Commit** `"Editor: mostra originale, traduci in italiano, en → it"`.

---

### Task 11: Build, self-test e documentazione

**Files:**
- Modify: `app/requirements.txt`, `packaging/macos/build_mac.py`, `packaging/windows/build_windows.py`, `app/self_test.py`, `CLAUDE.md`, `packaging/README.md` (se elenca le dipendenze)
- Test: `app/tests/test_self_test.py`

**Interfaces:**
- Produces:
  - `self_test.check_translation() -> str`:
    - importa `llama_cpp` e ne legge la versione;
    - **non** carica un modello: il modello non è nell'app;
    - messaggio `"llama-cpp-python <versione> caricato"`;
    - è nella lista di `run_checks`.

- [ ] **Step 1: Write the failing test**

```python
def test_check_translation_reports_version(monkeypatch):
    monkeypatch.setitem(sys.modules, "llama_cpp", types.SimpleNamespace(__version__="0.3.38"))
    assert self_test.check_translation() == "llama-cpp-python 0.3.38 caricato"
    assert self_test.check_translation in self_test.DEFAULT_CHECKS   # o il nome reale della lista
```

- [ ] **Step 2: Run, verify FAIL.**
- [ ] **Step 3: Implement.**
  - **`requirements.txt`:** `llama-cpp-python==0.3.38`, con il commento "traduzione
    (facoltativa); su macOS ARM compilare con CMAKE_ARGS=-DGGML_METAL=on".
  - **PyInstaller:** `--collect-all llama_cpp` su mac e Windows, come per sherpa-onnx.
  - **Bundle macOS:** controllare con `check_bundle.py` che `libllama`/`libggml*` siano
    dentro il bundle.
  - **`CLAUDE.md`:** voce "Traduzione" in Trappole note:
    - moduli e flusso;
    - modello e formato dei turni;
    - cache in `app_cache_dir()/translations`;
    - regola dei reel;
    - `release_model` prima del traduttore;
    - worker finti con il segnale `language`.

    Più la riga di `tools/traduzione_prova.py` vicino a quella del benchmark.
- [ ] **Step 4: Run** il test, tutta la suite e `ruff check app tools`. Expected: PASS.
- [ ] **Step 5: Build di prova**, solo se l'utente lo chiede: richiede tempo e disco.
  - `bash packaging/macos/apple-silicon/build.sh`, poi `--self-test` sull'app.
  - Se non si fa, va scritto nel registro.
- [ ] **Step 6: Commit** `"Build: llama-cpp-python nell'app, self-test e documentazione"`.

# Traduzione — Fase 0 (prova dei modelli) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** misurare TranslateGemma 4B e Gemma 3 4B-it (GGUF Q4_K_M, llama.cpp) su clip FLEURS
inglesi con il riferimento italiano, e fissare modello, dimensione del blocco, velocità di
partenza e sorgente del download per le fasi 1–5.

**Architecture:**
- La logica che non dipende dal modello va **già nel modulo definitivo** `app/core/translation.py`:
  limite di caratteri, prompt numerato, lettura della risposta, ciclo a blocchi con dimezzamento
  e condensazione. Così la prova misura l'algoritmo che userà l'app, e la fase 1 lo estende.
- `tools/traduzione_prova.py` collega Whisper (`engine.transcribe`), llama.cpp e le misure.
- `tools/prepara_fleurs.py` impara a preparare clip in inglese con il riferimento italiano.

**Tech Stack:** Python 3.11 (`.venv` del checkout principale:
`/Users/klay_flurry/Desktop/videoSRT/Video-to-SRT-public/.venv`), faster-whisper,
`llama-cpp-python` (Metal), `huggingface_hub` (già installato con faster-whisper), pytest.

**Spec:** `docs/superpowers/specs/2026-12-01-traduzione-design.md` (sezioni "Il modulo di
traduzione" e "Fasi", punto 0).

## Global Constraints

- Docstring e commenti in italiano; nomi in inglese; `from __future__ import annotations`;
  ~100 colonne; niente `print()` in `app/`. Negli strumenti in `tools/` `print` è ammesso, come
  in `benchmark.py`.
- `core/` non importa da `ui/`; nessun `sys.platform` fuori da `platform_support.py`.
- **Ogni download** (pacchetto pip, audio FLEURS, modello GGUF) solo dopo un sì esplicito
  dell'utente, con nome del file, provenienza e dimensione.
- I modelli vanno nella cache di Hugging Face (`hf_hub_download`), mai nel repository.
- Nessun test di CI usa llama.cpp o un modello vero: `llama_cpp` si importa solo dentro lo
  strumento.
- Limite di caratteri per sottotitolo = min(`max_lines` × `max_chars_per_line`,
  ⌊durata × `max_cps`⌋) dai `ReadabilityLimits` del formato.
- Contesto: le ultime **10** righe già tradotte. Condensazione: **una** richiesta per riga.
- Non committare `_build_speakers`, `.superpowers/`, né i risultati grezzi delle clip.
- Commit solo dei file toccati; niente push.

## Review Focus

1. **Preambolo o chiusura del modello** ("Here are the translations:"): le righe non numerate
   si ignorano, non fanno fallire il blocco.
2. **Il modello ripete "[max 40]"** davanti alla traduzione: va tolto dal testo.
3. **Numerazione sbagliata**: il blocco parte da 11 perché continua il contesto, oppure manca
   un numero o è doppio. La lettura dà `None`, il blocco si dimezza e il testo non finisce sul
   sottotitolo sbagliato.
4. **Sottotitolo vuoto o solo "♪"**: resta una riga numerata, con il conteggio giusto.
5. **Clip senza riferimento italiano** (la scena di film dell'utente): lo strumento scrive
   l'SRT tradotto e salta chrF senza errori.

Le voci 1–4 sono test del Task 1, la 5 del Task 3.

---

### Task 1: `core/translation.py`, prompt, lettura e ciclo a blocchi

**Files:**
- Create: `app/core/translation.py`
- Test: `app/tests/test_translation.py`

**Interfaces:**
- Produces (usati dal Task 3 e dalla fase 1):
  - `LANGUAGE_NAMES: Dict[str, str]` = `{"en": "English", "it": "Italian", "es": "Spanish",
    "fr": "French", "de": "German"}`
  - `char_budget(duration: float, limits: ReadabilityLimits) -> int`
  - `build_prompt(lines: Sequence[str], budgets: Sequence[int], source_lang: str,
    target_lang: str, context: Sequence[str] = (), glossary: Sequence[str] = ()) -> str`
  - `build_condense_prompt(source: str, translation: str, budget: int, target_lang: str) -> str`
  - `parse_numbered(reply: str, n: int) -> Optional[List[str]]`
  - `@dataclass TranslationStats`: `blocks: int = 0`, `blocks_ok_first: int = 0`,
    `splits: int = 0`, `condense_requests: int = 0`, `over_budget: int = 0`
  - `translate_cues(texts: Sequence[str], budgets: Sequence[int],
    complete: Callable[[str], str], *, source_lang: str, target_lang: str,
    block_size: int = 25, glossary: Sequence[str] = (),
    on_block: Optional[Callable[[int, int], None]] = None) -> Tuple[List[str], TranslationStats]`.
    `on_block(fatti, totale)` riceve i sottotitoli tradotti fin qui.

- [ ] **Step 1: Scrivere i test che falliscono**

```python
from core.transcription_config import ReadabilityLimits
from core.translation import (build_prompt, char_budget, parse_numbered, translate_cues)

def test_char_budget_takes_the_tighter_limit():
    film = ReadabilityLimits()                          # 2 × 42, max_cps 20
    assert char_budget(2.0, film) == 40                 # 2 s × 20 cps
    assert char_budget(5.0, film) == 84                 # 2 righe × 42
    assert char_budget(5.0, film.with_format("reel")) == 32
    assert char_budget(0.0, film) == 1                  # mai zero

def test_prompt_numbers_lines_with_limits_and_context():
    p = build_prompt(["Hello there.", "♪"], [40, 12], "en", "it",
                     context=["Ciao."], glossary=["Netflix"])
    assert "1. [max 40] Hello there." in p and "2. [max 12] ♪" in p
    assert "from English to Italian" in p and "Netflix" in p and "Ciao." in p

def test_parse_ignores_chatter_and_echoed_limits():
    reply = "Here are the translations:\n1. [max 40] Ciao a tutti.\n2) ♪\nHope this helps!"
    assert parse_numbered(reply, 2) == ["Ciao a tutti.", "♪"]

@pytest.mark.parametrize("reply", [
    "11. Ciao.\n12. ♪",                 # numerazione che continua il contesto
    "1. Ciao.",                          # ne manca uno
    "1. Ciao.\n1. Di nuovo.\n2. ♪",      # numero doppio
])
def test_parse_rejects_wrong_numbering(reply):
    assert parse_numbered(reply, 2) is None

def test_wrong_count_splits_the_block_and_keeps_order():
    calls = []
    def complete(prompt):
        calls.append(prompt)
        n = prompt.count("[max ")
        if n > 1 and len(calls) == 1:
            return "1. solo una riga"                    # primo tentativo sbagliato
        return "\n".join(f"{i}. it{i}" for i in range(1, n + 1))
    lines, stats = translate_cues(["a", "b", "c", "d"], [40] * 4, complete,
                                  source_lang="en", target_lang="it", block_size=4)
    assert len(lines) == 4 and stats.splits == 1 and stats.blocks_ok_first == 0

def test_too_long_line_is_condensed_once_then_kept():
    def complete(prompt):
        if "[max " in prompt:
            return "1. " + "x" * 30
        return "y" * 25                                  # condensata, ancora troppo lunga
    lines, stats = translate_cues(["hi"], [20], complete, source_lang="en",
                                  target_lang="it")
    assert lines == ["y" * 25] and stats.condense_requests == 1 and stats.over_budget == 1

def test_context_is_last_ten_translated_lines():
    seen = []
    def complete(prompt):
        seen.append(prompt)
        n = prompt.count("[max ")
        return "\n".join(f"{i}. t{len(seen)}_{i}" for i in range(1, n + 1))
    translate_cues([str(i) for i in range(30)], [40] * 30, complete,
                   source_lang="en", target_lang="it", block_size=15)
    assert "t1_6" in seen[1] and "t1_5" not in seen[1]   # solo le ultime 10 del blocco 1
```

- [ ] **Step 2: Eseguirli e vederli fallire**

Run (dalla root del worktree): `QT_QPA_PLATFORM=offscreen ../../../.venv/bin/python -m pytest app/tests/test_translation.py -q`
Expected: FAIL con `ModuleNotFoundError: No module named 'core.translation'`.

- [ ] **Step 3: Implementare `app/core/translation.py`**

Docstring del modulo in italiano: rimanda alla spec e dice che il modulo non dipende dal
modello. Il prompt è in inglese, perché Gemma segue meglio le istruzioni in inglese. Testo
esatto di `build_prompt` (con `N`, i nomi delle lingue, il glossario solo se non vuoto, il
contesto solo se non vuoto):

```
Translate these {N} numbered subtitles from {Source} to {Target}.
Rules:
- Return exactly {N} lines, numbered 1 to {N}, one per subtitle, in the same order.
- Never merge or split subtitles. If a sentence continues in the next subtitle, translate it so it continues there too.
- Keep each line within the character limit shown in brackets; condense like a professional subtitler when needed.
- Keep these terms unchanged: {glossary, separati da ", "}
- Output only the numbered lines.

Previous subtitles, already translated (context only, do not output them):
{una riga per elemento del contesto}

Subtitles:
1. [max {budget}] {testo, con gli a capo sostituiti da uno spazio}
```

Testo di `build_condense_prompt`:

```
Shorten this {Target} subtitle to at most {budget} characters, keeping the meaning of the original.
Original: {source}
Subtitle: {translation}
Output only the shortened subtitle.
```

Regole di lettura e del ciclo:
- `parse_numbered`: una riga vale se corrisponde a `^\s*(\d+)[.)]\s*(?:\[max \d+\]\s*)?(.*?)\s*$`,
  le altre si ignorano. Il risultato è valido solo se i numeri trovati sono esattamente
  `1..n`, ognuno una volta.
- `translate_cues`: blocchi consecutivi di `block_size`.
  - Se la lettura fallisce: con più di una riga si dimezza (`splits += 1`) e si traducono le due
    metà, in ordine. Con una riga sola si prende la risposta intera, con gli a capo sostituiti
    da spazi.
  - Le righe con `len > budget` si mandano a `build_condense_prompt`, una volta: si tiene la
    prima riga non vuota della risposta se è più corta, e `over_budget` conta quelle ancora
    troppo lunghe.
  - Il contesto sono le ultime 10 righe tradotte, in qualsiasi blocco.

- [ ] **Step 4: Eseguire i test e vederli passare**

Run: lo stesso comando dello Step 2, più `ruff check app`.
Expected: tutti PASS; ruff senza errori.

- [ ] **Step 5: Commit**

```bash
git add app/core/translation.py app/tests/test_translation.py
git commit -m "Traduzione: prompt numerato, lettura della risposta e ciclo a blocchi"
```

---

### Task 2: FLEURS in inglese con il riferimento italiano

**Files:**
- Modify: `tools/prepara_fleurs.py`
- Test: `app/tests/test_prepara_fleurs.py` (importa lo strumento aggiungendo `tools/` a `sys.path`)

**Interfaces:**
- Produces: `parallel_text(source_rows: Iterable[list], target_rows: Iterable[list])
  -> Dict[str, Tuple[str, str]]`. Associa nome del file → (testo nella lingua del video, testo
  nella lingua di arrivo), abbinando le righe per id FLEURS (colonna 0). Le frasi senza
  traduzione si scartano.
- Nuove opzioni: `--lingua` (predefinita `it_it`, come oggi) e `--traduzione` (es. `it_it`).
  Con `--traduzione` si scrive anche `riferimenti_<cod>/<clip>.txt`, una frase per riga
  nell'ordine dell'audio, con `<cod>` = prime due lettere (`it`). `riferimenti/<clip>.srt`
  resta nella lingua del video.

- [ ] **Step 1: Test che fallisce**

```python
def test_parallel_text_matches_by_fleurs_id():
    en = [["7", "a.wav", "Hello."], ["8", "b.wav", "Bye."]]
    it = [["7", "x.wav", "Ciao."]]
    assert parallel_text(en, it) == {"a.wav": ("Hello.", "Ciao.")}
```

- [ ] **Step 2: Vederlo fallire** (`ImportError` su `parallel_text`).
- [ ] **Step 3: Implementare.** `BASE` diventa una funzione della lingua. Senza
  `--traduzione` il comportamento e i file scritti restano identici a oggi.
- [ ] **Step 4: Test e ruff** (`ruff check app tools`): PASS.
- [ ] **Step 5: Commit** — `"prepara_fleurs: clip in un'altra lingua con il riferimento tradotto"`.

---

### Task 3: `tools/traduzione_prova.py`

**Files:**
- Create: `tools/traduzione_prova.py`
- Test: `app/tests/test_traduzione_prova.py` (`tools/` su `sys.path`)

**Interfaces:**
- Consumes: Task 1 (`char_budget`, `translate_cues`, `TranslationStats`), `engine.transcribe`,
  `engine._model_cache`, `core.transcription_config.TranscriptionConfig` e `ReadabilityLimits`.
- Produces:
  - `chrf(hyps: Sequence[str], refs: Sequence[str]) -> float`: chrF di corpus, 0–100,
    n-grammi di caratteri 1–6, spazi tolti, β = 2. È la stessa definizione di chrF di
    sacrebleu con le impostazioni predefinite (nc=6, nw=0), senza la dipendenza.
  - `gemma_turn(prompt: str) -> str` =
    `"<start_of_turn>user\n{prompt}<end_of_turn>\n<start_of_turn>model\n"`.
  - `split_by_words(text: str, start: float, end: float, max_words: int = 3)
    -> List[Tuple[float, float, str]]`: rispezza per il Dinamico. Tempi delle parole da
    `core.word_timing.word_spans(Subtitle(start, end, text))`, cioè in proporzione; gruppi di
    `max_words` parole.
  - CLI: `traduzione_prova.py <cartella> <modello.gguf> <uscita.json> [--blocco 25]
    [--formato film|reel] [--dinamico] [--lingua en] [--srt]`, e
    `traduzione_prova.py --riassunto a.json b.json …`.

- [ ] **Step 1: Test che falliscono**

```python
def test_chrf_bounds():
    assert chrf(["ciao a tutti"], ["ciao a tutti"]) == pytest.approx(100.0)
    assert chrf(["zzz"], ["ciao"]) == pytest.approx(0.0)
    assert 0 < chrf(["ciao a tutti"], ["ciao a voi"]) < 100

def test_split_by_words_covers_the_span_in_order():
    parts = split_by_words("uno due tre quattro cinque", 10.0, 15.0, 3)
    assert [p[2] for p in parts] == ["uno due tre", "quattro cinque"]
    assert parts[0][0] == 10.0 and parts[-1][1] == 15.0 and parts[0][1] <= parts[1][0]

def test_clip_without_reference_has_no_chrf(tmp_path):
    entry = score_clip(["Ciao."], tmp_path / "riferimenti_it" / "x.txt")
    assert "chrf" not in entry
```

(`score_clip(lines: Sequence[str], ref_path: Path) -> dict` è l'aiuto che calcola le misure di
una clip; con il file mancante restituisce il dict senza `chrf`.)

- [ ] **Step 2: Vederli fallire.**
- [ ] **Step 3: Implementare lo strumento.**
  - Le trascrizioni vanno in cache in `<cartella>/trascrizioni/<clip>.<formato>.json`, così
    Whisper gira una volta sola per clip.
  - Prima di caricare il GGUF si libera Whisper: `engine._model_cache` a `None` più
    `gc.collect()`.
  - llama.cpp: `Llama(model_path, n_gpu_layers=-1, n_ctx=4096, verbose=False)`;
    `create_completion(gemma_turn(p), temperature=0, max_tokens=1024)`.
  - JSON per modello:
    - `model`, `blocco`, `formato`, `load_s`, `cues`, `secs`, `cues_per_s`;
    - `peak_rss_mb` (`resource.getrusage(...).ru_maxrss`, in byte su macOS);
    - i conti di `TranslationStats`;
    - `chrf` di corpus sulle clip con riferimento;
    - `clips` con le righe tradotte.
  - `--srt` scrive `<cartella>/tradotti_<stem del modello>/<clip>.srt`, con
    `core.srt_io.write_srt(subtitles, path)`. Con `--dinamico`
    applica prima `split_by_words`.
  - `--riassunto` stampa una tabella con una riga per JSON: chrF, % blocchi giusti al primo
    colpo, % righe entro il limite, sottotitoli al secondo, memoria di picco.
- [ ] **Step 4: Test e ruff: PASS.**
- [ ] **Step 5: Commit** — `"Strumento traduzione_prova: misura dei modelli di traduzione"`.

---

### Task 4: Download (con permesso), esecuzione e risultati

Niente codice dell'app. Ogni download qui sotto si fa **solo** dopo il sì dell'utente in chat.

- [ ] **Step 1: Trovare le sorgenti senza scaricare.**
  - Con l'API di Hugging Face (`HfApi().list_repo_files`, `get_paths_info` per le dimensioni)
    trovare un GGUF Q4_K_M di **TranslateGemma 4B** e uno di **Gemma 3 4B-it**.
  - Annotare repository, licenza e se l'accesso è riservato (gated). Un repository riservato
    richiederebbe un account: in quel caso preferire un repository pubblico che ridistribuisce
    sotto la licenza Gemma, e annotarlo.
  - Per `llama-cpp-python` leggere su PyPI la versione e la dimensione del pacchetto sorgente.
    Su macOS si compila con Metal: servono gli strumenti da riga di comando di Xcode.
- [ ] **Step 2: Chiedere il permesso**, in un solo messaggio, per:
  - `llama-cpp-python` (PyPI) nella `.venv`;
  - l'audio FLEURS `en_us` (`--mb 50`) e i file `test.tsv` di `en_us` e `it_it` (Hugging Face,
    `google/fleurs`);
  - i due GGUF.

  Con nome del file, provenienza e dimensione per ognuno. Attendere il sì.
- [ ] **Step 3: Installare e scaricare.**
  - `/Users/klay_flurry/Desktop/videoSRT/Video-to-SRT-public/.venv/bin/pip install llama-cpp-python`. Controllo: `python -c "import llama_cpp"`
    termina senza errori.
  - Clip: `.venv/bin/python -I tools/prepara_fleurs.py ~/Downloads/fleurs_en/clip --lingua
    en_us --traduzione it_it --mb 50`.
  - Modelli: `hf_hub_download` di ognuno dei due GGUF.
- [ ] **Step 4: Eseguire**, in background perché ognuna dura più di 2 minuti:
  - per ogni modello, film con `--blocco 25 --srt`;
  - poi solo il migliore con `--blocco 15` e `--blocco 35`;
  - poi il migliore con `--formato reel --srt` e `--formato reel --dinamico --srt` su una clip.

  Infine `--riassunto` su tutti i JSON.
- [ ] **Step 5: Prova a orecchio.** Chiedere all'utente il percorso di una scena di film in
  inglese con dialoghi; eseguire il migliore con `--srt` su una cartella che contiene solo
  quella scena; aprire l'SRT tradotto nell'app (Apri) e farlo giudicare all'utente, insieme
  agli SRT reel e Dinamico.
- [ ] **Step 6: Scrivere `docs/plans/traduzione-fase0-risultati.md`**, che diventa l'ingresso
  del piano delle fasi 1–5:
  - la tabella del riassunto;
  - il modello scelto e perché;
  - la dimensione del blocco;
  - la velocità di partenza (`secs` per sottotitolo, da usare per
    `progress/translate_secs_per_cue/<modello>`);
  - la memoria di picco;
  - la sorgente del download (repository, file, dimensione, licenza);
  - le correzioni al prompt, se servite;
  - il giudizio dell'utente su film, reel e Dinamico.

  Commit: `"Traduzione: risultati della prova dei modelli"`.
- [ ] **Step 7: Cancellare dalla cache il modello scartato**, come previsto dalla spec, e dire
  all'utente quanto spazio si è liberato.

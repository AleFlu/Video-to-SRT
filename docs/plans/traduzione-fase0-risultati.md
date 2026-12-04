# Traduzione — risultati della fase 0 (prova dei modelli)

1 dicembre 2026. Piano: `docs/superpowers/plans/2026-12-01-traduzione-fase0.md`. Design:
`docs/superpowers/specs/2026-12-01-traduzione-design.md`. Questo file è l'ingresso del piano
delle fasi 1–5.

## Decisione finale (2 dicembre)

- **Modello: Gemma 4 E4B-it Q4_0.** File `gemma-4-E4B-it-Q4_0.gguf` da
  `ggml-org/gemma-4-E4B-it-GGUF`, 4,59 GB, licenza Apache 2.0.
- **Perché:**
  - chrF 48,98 con il prompt scelto, contro 45,0 di Gemma 3;
  - 1,7 s per sottotitolo, contro 3,1;
  - nella scena di Pulp Fiction le frasi hanno molto più senso.
  Dettagli in "Gemma 4 E4B" più sotto.
- **Prompt: la "via di mezzo"**, scelta dall'utente.
  - Al prompt attuale si aggiungono tre regole: senso dei modi di dire; parolacce solo
    dove l'originale le ha e suonano naturali, mai aggiunte né censurate con asterischi;
    "tu" tra chi si conosce.
  - Il prompt per accorciare chiede di tenere significato e tono.
  - Il testo esatto è in "Prompt di mezzo" più sotto.
- **Blocco:** 25.
- **Memoria di picco:** circa 3,9 GB. Ci sta in 8 GB solo con Whisper già liberato.
- **Stima di partenza per la Home:** 1,7 s per sottotitolo.
- **Gemma 3** è cancellato dalla cache. La sezione "Scelte" qui sotto è la decisione del
  1 dicembre tra Gemma 3 e TranslateGemma, superata da questa.

## Come è stata fatta

- **Computer:** MacBook Pro M1 con 8 GB di RAM. llama.cpp 0.3.38 (`llama-cpp-python`), con
  tutti i layer sulla GPU (Metal). Whisper large-v3 non era in memoria durante le
  traduzioni: le trascrizioni erano già in cache.
- **Clip:** 10 clip FLEURS in inglese di circa 2 minuti ciascuna, 19 minuti di parlato in
  tutto, con il riferimento italiano. Preparate con `tools/prepara_fleurs.py --lingua
  en_us --traduzione it_it --mb 50`.
- **Sottotitoli originali:** trascritti dall'app in formato FILM, sono 247. Per il reel si
  è usata una clip, con 57 sottotitoli.
- **Strumento:** `tools/traduzione_prova.py`, con l'algoritmo definitivo di
  `core/translation.py` (blocchi, dimezzamento, condensazione).
- **chrF:** misura l'intera catena audio → testo inglese → italiano, quindi comprende anche
  gli errori di Whisper. Serve a confrontare, non come voto assoluto.

## Riassunto

| Prova | Modello | Blocco | Formato | chrF | Blocchi giusti al 1° colpo | Righe entro il limite | Sottotitoli/s | Memoria |
|---|---|---|---|---|---|---|---|---|
| tg_film25 | TranslateGemma 4B Q4_K_M | 25 | film | **46,7** | 86 % | 94 % | 0,28 | 2,99 GB |
| g3_film25 | Gemma 3 4B-it Q4_K_M | 25 | film | 45,0 | 93 % | 96 % | 0,32 | 2,97 GB |
| g3_film15 | Gemma 3 4B-it Q4_K_M | 15 | film | 45,0 | 95 % | 97 % | 0,29 | 3,07 GB |
| g3_film35 | Gemma 3 4B-it Q4_K_M | 35 | film | 45,4 | 90 % | 96 % | 0,32 | 3,13 GB |
| g3_reel | Gemma 3 4B-it Q4_K_M | 25 | reel | 42,5 | 67 % | 91 % | 0,38 | 3,09 GB |
| g3_dinamico | Gemma 3 4B-it Q4_K_M | 25 | dinamico | 42,5 | 67 % | 91 % | 0,38 | 3,13 GB |

Conti grezzi con blocco 25 in formato FILM:
- **Gemma 3:** 14 blocchi; 1 dimezzamento; 97 richieste di condensazione; 10 righe ancora
  troppo lunghe; 3,1 s per sottotitolo.
- **TranslateGemma:** 4 dimezzamenti; 100 richieste di condensazione; 14 righe ancora troppo
  lunghe; 3,6 s per sottotitolo.

## Scelte (1 dicembre, superate dalla decisione finale)

- **Modello: Gemma 3 4B-it, Q4_K_M.** Le ragioni:
  - **chrF:** solo 1,7 punti sotto TranslateGemma.
  - **Righe:** rispetta meglio "N righe in, N righe out" (93 % contro 86 %, un dimezzamento
    contro quattro) ed è il 15 % più veloce.
  - **Tempi:** soprattutto, conserva le frasi che continuano nel sottotitolo dopo, e da
    questo dipendono i tempi giusti. TranslateGemma tende invece a riscrivere e chiudere ogni
    riga. Per esempio "and what things … will make them do or not do certain things. The"
    diventa "E quali fattori ambientali li spingono a fare/non fare?". Gemma 3 lascia "… Il"
    al sottotitolo dopo, come chiede il prompt.
  - **Uso previsto:** TranslateGemma è fatto per tradurre un testo alla volta con il suo
    formato; il prompt numerato per lui non è un uso previsto.
- **Download:** `ggml-org/gemma-3-4b-it-GGUF`, file `gemma-3-4b-it-Q4_K_M.gguf`, 2,49 GB,
  licenza Gemma. Il repository è pubblico e non chiede di accedere; è dell'organizzazione del
  progetto llama.cpp.
- **Dimensione del blocco: 25.**
  - Con 15 i blocchi giusti al primo colpo salgono al 95 %, ma è più lento: il prompt fisso
    si ripete più spesso.
  - Con 35 i blocchi giusti scendono al 90 %.
  - Il chrF è uguale entro lo 0,5.
- **Memoria di picco:** circa 3 GB con il modello caricato. Sta in 8 GB solo se Whisper è
  stato liberato prima, come prevede il design.

## Velocità: il problema da risolvere nelle fasi 1–5

Misure fatte con Gemma 3. Con Gemma 4 E4B si scende a 1,7 s per sottotitolo, circa 45
minuti per un film di 2 ore. Anche con Gemma 4 il 37 % delle righe chiede una
condensazione (91 su 247), quindi le proposte qui sotto restano valide.

- **Misure:** 3,1 s per sottotitolo, quindi 0,32 sottotitoli al secondo. Un film di 2 ore
  ha circa 1.500 sottotitoli e richiederebbe circa **80 minuti** di traduzione. La stima della
  proposta (15–25 minuti) era sbagliata. La GPU è attiva, ma su questo M1 da 8 GB si arriva a
  10 token al secondo in generazione e 96 token al secondo nella lettura del prompt.
- **Da dove viene il tempo:** **circa il 40 % delle righe** (97 su 247) chiede una
  condensazione separata, con un prompt suo. 46 righe inglesi erano già oltre il limite
  calcolato con `max_cps` 20.
- **Proposte per le fasi 1–5**, da misurare con lo stesso strumento:
  1. **Condensare a blocchi:** tutte le righe troppo lunghe di un blocco in una sola
     richiesta numerata, invece di una richiesta per riga. Si passa da circa 97 richieste a
     circa 14 e dovrebbe togliere buona parte di quel 40 %.
  2. **Tolleranza:** condensare solo le righe oltre il limite di più del 10 %. Le altre
     restano e l'editor le segnala come oggi (caratteri al secondo).
  3. **Velocità di partenza per la stima della Home:** 3,1 s per sottotitolo
     (`progress/translate_secs_per_cue/gemma-3-4b-it-Q4_K_M`). Poi la si aggiorna con le
     misure vere, come per Whisper.
- **Il reel va meglio, ma per poco:** 2,65 s per sottotitolo.

## Reel e Dinamico: tradurre sottotitolo per sottotitolo non basta

- I sottotitoli REEL sono pezzi di frase da 1 riga e 32 caratteri. Tradotti uno a uno danno
  un italiano a pezzi: "i lenti canali / di comunicazione / stili nell'Occidente /
  rimanere indietro di 25-30 anni".
- Il modello rispetta il numero di righe peggio: 67 % dei blocchi al primo colpo, con 2
  dimezzamenti su 3 blocchi. Il chrF scende a 42,5.
- Il Dinamico, rispezzato in blocchi di 3 parole dentro ogni sottotitolo, eredita gli stessi
  errori e crea blocchi da una parola sola ("di").

**Proposta per le fasi 1–5:** nei reel l'unità da tradurre è la **frase**, non il
sottotitolo.
- Si uniscono i sottotitoli consecutivi fino alla fine della frase (punteggiatura, pausa o
  cambio di voce).
- Si traduce la frase intera.
- Poi la si ridivide **con l'impaginazione dell'app** (`core.subtitle_layout`, regole REEL o
  Dinamico) dentro l'intervallo di tempo della frase, con i tempi delle parole stimati in
  proporzione.

I tempi di inizio e fine di ogni frase restano quelli dell'audio. Dentro la frase i tagli si
spostano un poco, e per un reel va bene. Questo cambia la regola "ogni sottotitolo tradotto
eredita i tempi del suo originale" **solo per i reel**. Va confermato con l'utente prima del
piano.

## Giudizio a orecchio

**Scena:** Pulp Fiction, "The Bonnie Situation" (2 min 25 s, dialogo serrato con
parolacce), formato FILM, 50 sottotitoli.

**Misure:**
- 141 s in tutto, compresa la trascrizione con Whisper nello stesso processo.
- Righe: 2 blocchi, entrambi giusti al primo colpo.
- Condensazione: 20 richieste su 50 righe (di nuovo il 40 %); 2 righe sono rimaste troppo
  lunghe.
- Memoria di picco: 2,6 GB.

**Lettura dell'SRT (prima del giudizio dell'utente):**
- **Tempi e continuità:** la frase che continua resta al sottotitolo dopo ("se Bonnie torna
  a casa e trova / Corpo morto in casa"). La riga dopo però comincia con la maiuscola.
- **Errori di senso del modello (non di Whisper):**
  - "Io e Vincent / sarebbero stati soddisfatti": la persona del verbo è sbagliata.
  - "make me forget that I love my wife" diventa "mi farà dimenticare mia moglie".
  - "get the fuck out of my house" diventa "vai a quel posto".
  - "You don't want to fuck my shit up" diventa "Rovina le mie cose".
- **Errori di italiano:** "mi divorzio", "rovisterai", "Sa," (dà del lei a un amico).
- **Effetto della condensazione:** "no marriage counseling, no trial separation" diventa
  "niente terapia/separazione".
- **Registro:** le parolacce quasi sparite ("roba gourmet" per "gourmet shit"). La parola
  "nigger" diventa "negro" e una volta "nero", quindi non in modo coerente.
- **Errori di Whisper:** "Nice brings", "It's cool in the gang". Vengono tradotti come
  sono.

**Giudizio dell'utente:** i tempi sono perfetti e nel complesso la traduzione va bene. Il
problema sono le parolacce, tutte tagliate, e i modi di dire sbagliati.

**Due prove di prompt sulla stessa scena** (script provvisori, non nel repository):
- **v2:** al prompt si aggiungono queste regole:
  - tradurre il senso e i modi di dire;
  - tenere il registro e le parolacce, senza censurare;
  - dare del "tu" tra persone che si conoscono;
  - minuscola quando la frase continua.

  Anche il prompt per accorciare chiede di tenere il tono. Velocità: 3,4 s per
  sottotitolo.
- **v3:** come v2, senza la regola delle minuscole. In più, nel contesto le righe
  precedenti sono messe come coppie "inglese => italiano" e si aggiungono le 5 righe
  inglesi che seguono il blocco. Velocità: 3,6 s per sottotitolo.

**Esito:** gli errori si spostano, non spariscono.
- **Migliora:**
  - "Non farmi il furbo" per "Don't fucking Jimmy me";
  - "niente terapia, niente separazione";
  - "Voglio solo chiamare i miei";
  - il "tu" quasi sempre.
- **Peggiora o resta:**
  - "Che stronzata gourmet" (qui "shit" vuol dire "roba");
  - uno "stronzo" inventato;
  - "vai a fare a quel posto in cazzo";
  - "Mi le farai rovinare";
  - "rovisterai" resta;
  - in v3 una frase che continuava non continua più (17–18).
- **Minuscole:** la regola nel prompt non è rispettata. Si fa meglio nel codice: se il
  sottotitolo originale prima non chiude la frase, la traduzione comincia minuscola.

**Conclusione:** con un modello da 4B il prompt sposta gli errori di slang e modi di dire
ma non li toglie. Un modello più grande (Gemma 3 12B, circa 7 GB) non entra in 8 GB di RAM.

## Spazio su disco

- **Cancellati dalla cache di Hugging Face:** TranslateGemma
  (`models--mradermacher--translategemma-4b-it-GGUF`, 2,3 GB) e Gemma 3
  (`models--ggml-org--gemma-3-4b-it-GGUF`, 2,49 GB).
- **Resta:** Gemma 4 E4B, 4,59 GB.

## Gemma 4 E4B (aggiunto il 2 dicembre)

Gemma 4 è uscito ad aprile 2026, dopo la stesura del design. Si è provato il modello E4B, che
fa i calcoli di un modello da 4B ma ha più parametri; serve per i Mac da 8 GB.
- **File:** `ggml-org/gemma-4-E4B-it-GGUF`, file `gemma-4-E4B-it-Q4_0.gguf`, 4,59 GB,
  licenza Apache 2.0, nessuna richiesta di accesso.
- **llama.cpp:** l'0.3.38 installato lo carica.
- **Formato dei turni:** `<|turn>user\n…<turn|>\n<|turn>model\n`, con il ragionamento
  spento (`traduzione_prova.turn_for`).

| Prova | Modello | chrF | Blocchi giusti al 1° colpo | Righe entro il limite | Sottotitoli/s | Memoria |
|---|---|---|---|---|---|---|
| g3_film25 | Gemma 3 4B-it Q4_K_M | 45,0 | 93 % | 96 % | 0,32 | 2,97 GB |
| g4_film25 | Gemma 4 E4B-it Q4_0 | **48,6** | 93 % | 94 % | **0,59** | 3,93 GB |

- **Velocità:** 1,7 s per sottotitolo invece di 3,1, quindi un film di 2 ore richiede circa
  **45 minuti** invece di 80.
- **Condensazione:** 90 richieste contro 97; 15 righe sono rimaste troppo lunghe.
- **Memoria di picco:** circa 1 GB in più. Ci sta in 8 GB solo con Whisper già liberato.

**Scena di Pulp Fiction, prompt attuale:**
- **Il senso torna dove Gemma 3 sbagliava:**
  - "mi farà dimenticare che amo mia moglie";
  - "vattene dalla mia casa";
  - "saremmo stati soddisfatti";
  - "Sai" invece di "Sa";
  - "Stai rovinando la mia vita adesso".
- **Frasi che continuano:** la seconda parte comincia minuscola ("voglio aiutarti…",
  "dirai che…").
- **Errori:**
  - "Por Dio" (spagnolo);
  - "freeze-dried" lasciato in inglese;
  - "È il neri morto";
  - "Cada in casa";
  - "Non farmi cazzo" per "Don't fucking Jimmy me";
  - una riga inventata ("Questo cibo gourmet è fantastico").

**Scena di Pulp Fiction, prompt leggero** (senso dei modi di dire, registro e parolacce, "tu"):
- **Parolacce:** tornano ("Porca puttana", "cazzo", "merda").
- **Nuovi errori:**
  - censura da solo l'insulto razziale ("n***o");
  - usa "fare cazzate" in modo sbagliato ("Mi farai cazzate pesanti");
  - "avremmo bastato".
- **Su FLEURS:**
  - chrF 48,35 contro 48,6: uguale entro lo 0,3, quindi sul parlato normale il prompt
    leggero non costa niente;
  - velocità 0,57 sottotitoli al secondo;
  - 3 dimezzamenti;
  - 6 righe rimaste troppo lunghe.


**Prompt di mezzo** (richiesto dall'utente, scelto). È il prompt di `build_prompt` con tre
regole in più, inserite prima di "- Output only the numbered lines.":

```text
- Translate the meaning, not word for word: render idioms, slang and figures of speech with the natural expression an Italian speaker would use.
- Keep the tone of each line. Where the original swears, decide by the meaning: if a natural Italian swear word fits the sentence, use it; if not, use a strong but non-vulgar expression with the same meaning. Never add swear words the original does not have, and never censor words with asterisks.
- Characters who know each other use informal 'tu'.
```

Il prompt per accorciare diventa:

```text
Shorten this Italian subtitle to at most {budget} characters, keeping the meaning and the tone of the original.
Original: {testo originale su una riga}
Subtitle: {traduzione su una riga}
Output only the shortened subtitle.
```

Il resto (blocchi da 25, contesto delle ultime 10 righe tradotte, `[max N]`) è quello di
`core/translation.py` com'era al commit ec84bfb, quello delle misure.
- **Parolacce:** a metà strada ("Porca miseria", "roba", "Voglio dire, sai, cazzo").
  "Don't fucking Jimmy me" diventa "Non farmi cazzate": la migliore delle tre versioni.
- **Corretti:** "Cadavere in casa"; "Mi rovinerai la vita"; niente asterischi.
- **Peggiorano:**
  - l'insulto razziale si ammorbidisce in "nero" o sparisce ("Deposito per morti");
  - "avremmo bastato" resta;
  - "Vai di fretta" per "I suggest you get going".
- **Su FLEURS:**
  - chrF **48,98**, il migliore delle tre versioni (attuale 48,6, con parolacce 48,35);
  - velocità 0,57 sottotitoli al secondo;
  - 3 dimezzamenti;
  - 14 righe rimaste troppo lunghe.

**Giudizio dell'utente su Gemma 4:** sceglie la via di mezzo.

## Verifiche delle fasi 1–5 (2 dicembre)

### "Automatica" sul parlato italiano (Task 7)

`tools/benchmark.py ~/Downloads/fleurs_it/clip … --lingua it`, poi `--lingua auto
--confronta`, 9 clip FLEURS italiane (1769 parole di riferimento):

- **testo identico su tutte le 9 clip**: WER 2,6 % in entrambi i casi, primi 30 s 2,7 %,
  F1 di punti e ? 94,0 %, virgole 75,5 %, maiuscole sbagliate 1,6 %;
- tempo totale 1357 s con "Italiano", 1441 s con "Automatica" (+6 %). Le singole clip
  vanno da −15 % a +34 %: durante la misura giravano anche le suite di test, quindi i
  tempi sono rumorosi. Il rilevamento su 30 s di audio costa una passata di Whisper in più
  per file.

### Velocità del codice nuovo (Task 1)

Stesse 10 clip FLEURS inglesi, film, blocchi da 25, prompt "via di mezzo", Gemma 4 E4B
Q4_0, M1 8 GB:

| Misura | Tempo | Sottotitoli/s | Richieste di accorciamento | Righe troppo lunghe | chrF |
|---|---|---|---|---|---|
| fase 0, mattina del 2 dicembre | 436 s | 0,57 | 91 | 14 | 48,98 |
| fase 0, rilanciata a macchina libera | 813 s | 0,30 | 90 | 15 | — |
| codice nuovo, a macchina libera | 734 s | 0,34 | 12 | 19 | 51,59 |

- Nelle stesse condizioni il codice nuovo è circa il **10 % più veloce** del vecchio:
  accorciare a blocchi riduce le richieste da 90 a 12.
- Lo 0,57 della mattina non si ripete oggi nemmeno col codice vecchio: dipendeva dallo
  stato del Mac (memoria libera, GPU), non dal codice.
- La velocità di partenza della stima nella Home passa a **3,0 s per sottotitolo**
  (`MODEL["secs_per_cue"]`), il valore prudente di oggi; dopo la prima traduzione conta
  quella misurata sul computer.
- Un film di 2 ore (~1.500 sottotitoli) richiede quindi 45–75 minuti di traduzione,
  secondo lo stato del Mac.
- chrF più alto della fase 0 (51,59 contro 48,98): stesso prompt, ma ora i dialoghi si
  traducono riga per riga e la condensazione a blocchi tocca solo le righe oltre il 10 %.

## Ricerca del 4 dicembre: velocità e qualità

Scena di Pulp Fiction (50 sottotitoli, film) e 4 clip FLEURS, M1 8 GB, Gemma 4 E4B Q4_0.
Il codice dell'app è stato chiamato da uno script che misura ogni richiesta al modello.

**Velocità.**
- **Partenza:** 3,0 s per sottotitolo, come nell'app (3,2 col caricamento).
- **Dove va il tempo:** l'88 % è generazione, a 6–10 token/s; la lettura del prompt è il 12 %.
- **Causa:** la RAM. Il modello (~5 GB, letto dal file) non sta in 8 GB insieme a Chrome e alle altre app, e macOS lo rilegge dal disco.
  - Con 9–12 GB riletti durante una traduzione: 3,1–3,7 s per sottotitolo.
  - Con ~2 GB: 2,2–2,5 s.
  - Liberare il disco (da 1,3 a 35 GB) non è bastato: lo swap resta sui 4 GB.
- **Flash attention:** in 4 coppie di prove fatte nello stesso momento ha sempre vinto, in media del 12 % circa, con testo identico parola per parola. Ora è accesa.
- **L'1,7 s della fase 0** era il caso migliore, a macchina scarica.

**Qualità.**
- **Errori peggiori:** nascono dove una frase è spezzata tra due sottotitoli: "Io e Vincent / avremmo bastato", "Non c'è niente che / Mi farà dimenticare".
- **Rimedi provati e scartati:**
  - due regole in più nel prompt: spostano gli errori ("Por Dio", "il neri morto");
  - un secondo passaggio di revisione: corregge 1 riga su 50 e costa il 38 % di tempo.
- **Limite di lettura:**
  - 24 righe inglesi su 50 superano già i 20 caratteri/s;
  - con il 10 % di tolleranza 6 righe italiane restavano segnate dall'editor senza essere mai accorciate.
- **Adottato:**
  - ogni riga oltre il limite si accorcia;
  - nei film la frase spezzata si traduce intera e torna negli stessi sottotitoli (`split_like`), coi loro tempi, con i tagli in proporzione e mai dopo un articolo o una preposizione.

| Misura (Pulp Fiction) | Prima | Dopo |
|---|---|---|
| s per sottotitolo | 3,0 | 2,18 |
| righe oltre 20 caratteri/s | 10 | 7 |
| "Io e Vincent / …" | "avremmo bastato" | "saremmo stati soddisfatti" |
| "There's nothing that / …" | "Mi farà dimenticare che amo mia moglie?" | "Non c'è nulla / che mi faccia dimenticare che amo mia moglie, vero?" |

- **Su FLEURS (parlato letto, 4 clip):**
  - chrF 48,18 contro 49,17 (−1): la frase intera viene accorciata un po' di più;
  - l'italiano nei punti di taglio è più corretto (niente "Il Internet", "indipendent", minuscole a inizio sottotitolo);
  - più veloce: 2,47 s per sottotitolo.
- **Rapporto completo e script:** nella cartella note delle sessioni (`ricerca-traduzione.md`).

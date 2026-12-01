# Proposta: sottotitoli in italiano da un video in un'altra lingua

Stato: proposta, niente di implementato. Dicembre 2026.

## Il caso d'uso

Il caso più frequente: un video in un'altra lingua (inglese per lo più) da sottotitolare **in
italiano**. Oggi l'app trascrive nella lingua del parlato. Whisper sa tradurre, ma solo verso
l'inglese, quindi serve un passaggio di traduzione separato.

Requisiti (dall'utente):
- **locale**: niente cloud;
- **buona qualità** di traduzione, anche per i dialoghi dei film;
- **tempi dei sottotitoli giusti**: è la cosa più importante.

## L'idea chiave: i tempi non li tocca la traduzione

Nel sottotitolaggio professionale si lavora così: prima si fa un **"template"** nella lingua
originale, con sottotitoli già divisi e già sincronizzati sull'audio. Poi il traduttore
riempie **sottotitolo per sottotitolo**. I tempi restano quelli del template.

La proposta fa lo stesso. È quello che fanno anche i sistemi di ricerca recenti: FBK e HW-TSC
a IWSLT 2026 traducono per unità e tengono invariati i tempi della sorgente. Nell'app sarebbe
così:

1. **Trascrizione nella lingua originale**: c'è già (Whisper con i tempi di ogni parola,
   recupero del parlato saltato, VAD).
2. **Template**: l'impaginazione che c'è già, con le regole di FILM o REEL e i tagli a ogni
   cambio di voce, produce i sottotitoli con i loro tempi. **Da qui in poi i tempi non
   cambiano più.**
3. **Traduzione a blocchi**: si traducono 20–30 sottotitoli alla volta, numerati, insieme ai
   sottotitoli precedenti già tradotti come contesto. Il modello deve restituire **lo stesso
   numero di righe**, una per sottotitolo. Così ogni riga italiana eredita esattamente
   l'inizio e la fine del suo sottotitolo. Siccome il modello vede tutto il blocco, una frase
   che scavalca due sottotitoli si traduce intera e si distribuisce tra i due: niente italiano
   "a pezzi".
4. **Lunghezza massima per sottotitolo**: per ogni riga si calcola quanti caratteri ci stanno,
   dalla durata e dal limite di lettura (caratteri al secondo) e dalle righe del formato. Il
   numero si passa nel prompt ("massimo 38 caratteri"). L'italiano è più lungo dell'inglese
   del 15–20%, quindi va **condensato**, come fanno i sottotitolatori. Se una riga sfora, si
   richiede solo quella, più corta. L'a capo lo fa il codice che c'è già.
5. **Controlli**: se il numero di righe restituite non torna, si ritenta con un blocco più
   piccolo. In ultima istanza si traduce frase per frase e si redistribuisce in proporzione.
6. **Revisione nell'editor**: ogni sottotitolo tiene l'originale accanto all'italiano, per
   controllare mentre si ascolta.

### Che cosa dà il contesto alla traduzione

- **Glossario**: nomi, marchi e termini da non tradurre o da tradurre sempre allo stesso modo.
  È lo stesso campo che c'è già: oggi va a Whisper, qui andrebbe anche al traduttore.
- **Chi parla** (diarizzazione, c'è già): in italiano conta per il genere ("sono stanco/a") e
  per il tu/lei. Le righe arrivano al modello come "Persona 1: …".
- **Sottotitoli precedenti già tradotti**: mantengono coerenti termini e tono.

### Reel e parola evidenziata

Le parole italiane non hanno tempi propri: l'audio è in un'altra lingua. Dentro ogni
sottotitolo l'evidenziazione si stima in proporzione alla lunghezza delle parole. È meno
precisa di oggi, ma il sottotitolo nel suo insieme resta sincronizzato. Con "Dinamico" (2–3
parole) i blocchi sono così corti che lo scarto si nota poco.

## Il modello di traduzione

Per qualità e licenza aperta il candidato migliore oggi è **TranslateGemma** di Google
(gennaio 2026). È basato su Gemma 3, fatto apposta per tradurre, copre 55 lingue e
l'italiano, ed esiste in 4B, 12B e 27B. Nel rapporto tecnico, sul benchmark WMT24++ (MetricX,
più basso è meglio) il 12B fa 3,60, meglio di Gemma 3 27B generico; il 4B fa 5,32.

**Il limite vero è il computer.** Questo Mac è un M1 con **8 GB di RAM** e **6 GB liberi su
disco**.

| Modello | Memoria (4 bit) | Su questo Mac | Qualità |
|---|---|---|---|
| TranslateGemma 4B | ~3 GB | sì, dopo aver scaricato Whisper dalla memoria | buona |
| TranslateGemma 12B | ~7–8 GB | **no** (8 GB in tutto) | molto buona |
| NLLB-200 3,3B (CTranslate2) | ~3,5 GB | sì | più debole sui dialoghi |

Proposta:
- **4B come predefinito.** Il 12B si propone solo ai Mac con almeno 16 GB, come oggi si
  consiglia il modello Whisper in base alla RAM (`whisper_models.recommended_model`).
- I due modelli non stanno in memoria insieme: prima Whisper trascrive, poi si scarica e
  parte il traduttore.
- Il modello si scarica solo quando serve, con conferma, come i modelli Whisper. Con 6 GB
  liberi oggi il 4B ci starebbe appena: conviene liberare spazio.

**Da verificare prima di scegliere** (fase 0): TranslateGemma è addestrato a tradurre testo,
quindi non è detto che rispetti bene "N righe in, N righe out" e "massimo 38 caratteri". Un
modello generico istruito, come Gemma 3 4B-it, segue meglio i vincoli ma traduce un po'
peggio. Va misurato, non deciso a priori.

### Su che cosa gira

**llama.cpp** (tramite `llama-cpp-python`) con modelli GGUF a 4 bit: usa la GPU del Mac
(Metal) e funziona anche su Windows, che l'app supporta. MLX sarebbe solo per Mac. Velocità
attesa per un 12B a 4 bit su un M1 da 16 GB: circa 6–8 parole-token al secondo; il 4B circa
3 volte di più.

Stime da misurare:
- un **reel** di 1 minuto, circa 150 parole: **meno di un minuto** di traduzione;
- un **film** di 2 ore, circa 1.500 sottotitoli: con il 4B **15–25 minuti**, che si
  aggiungono alla trascrizione.

## Fasi

0. **Prova sul campo (prima di tutto).** Uno script `tools/traduzione_prova.py` confronta
   TranslateGemma 4B, Gemma 3 4B-it e NLLB 3,3B. Clip di prova: **FLEURS** ha le stesse frasi
   lette in inglese e scritte in italiano, quindi dà un riferimento italiano vero per tutta la
   catena audio → testo → italiano (c'è già `tools/prepara_fleurs.py`), più una scena di film
   giudicata a orecchio. Misure:
   - qualità (chrF con sacrebleu, leggero);
   - righe restituite giuste (%);
   - righe entro la lunghezza massima (%);
   - tempo e memoria di picco su questo M1.
1. **Traduzione di base**: `core/translation.py`, che fa template → blocchi → righe
   1:1 → controlli. Nella Home una scelta "Sottotitoli in: lingua originale / italiano".
   `Subtitle` aggiunge l'originale (`source_text`), salvato nel `.v2srt`; l'editor lo mostra.
2. **Lunghezza e condensazione**: limite di caratteri per riga, ritentativi sulle righe
   troppo lunghe, segnalazione nell'editor di quelle ancora fuori misura.
3. **Contesto**: glossario al traduttore, voci per genere e tu/lei.
4. **Reel**: evidenziazione stimata nelle righe tradotte.

## Cosa NON fa questa proposta

- Niente traduzione dall'audio diretto (speech-to-text tradotto in un passo): si perderebbero
  i tempi delle parole e la revisione dell'originale.
- Niente cloud: si può aggiungere in futuro come opzione "alta qualità", senza cambiare la
  catena, perché il traduttore è un passo a sé.

## Fonti

- [TranslateGemma Technical Report (gennaio 2026)](https://arxiv.org/pdf/2601.09012v1)
- [FBK a IWSLT 2026: traduzione per sottotitolo e riallineamento ai tempi](https://aclanthology.org/2026.iwslt-1.7.pdf)
- [HW-TSC a IWSLT 2026: tempi della sorgente invariati](https://aclanthology.org/2026.iwslt-1.10.pdf)
- [Hermes (WWW 2026): il contesto limitato e come si raggruppano le righe](https://arxiv.org/pdf/2602.00597)
- [MLX e llama.cpp su M1 da 16 GB con un modello da 12B](https://hackernews-dynamic.seasondane.workers.dev/news/48414924)

# Roundtable event contract

Roundtable replaces the Spaces conversation view. Use [the replay fixture](../tests/replay.ndjson) as a working example. The shared validator lives in web/protocol.js. Production never imports the offline verifier.

## Requests

| Action | Method and path | Body or response |
| --- | --- | --- |
| Create | POST /api/runs | JSON body `{"ticker":"ASTER","goal":"short"}`. Respond with `{"run_id":"r1"}`. The creation response also accepts id. |
| Read | GET /api/runs/r1/events?after=0 | UTF-8 application/x-ndjson. Return complete events with seq above the cursor. |
| Ask | POST /api/runs/r1/commands | JSON body `{"command":"ask","target":"news","question":"What about margins?"}`. Any 2xx acknowledges receipt. The log supplies the interjection and reply. |

The ticker is required and uppercased. Goal is short, medium or long. An optional initial question uses the same ask command after creation. Human targets use chief, fundamental, technical or news. A blank initial question sends no command. The engine handles lane routing and question caps.

## Envelope and sequence

Every line is one JSON object with exactly these six fields.

```json
{"seq":1,"run_id":"r1","ts":"2026-12-14T15:00:01Z","type":"run_started","actor":"controller","payload":{"ticker":"ASTER","goal":"short","caps":{"calls":14,"rounds":2,"human":3}}}
```

Use a positive integer seq, the current nonempty run_id, a timestamp with timezone, a listed type and actor, and a payload object. The first new event must be run_started. A second start with a higher sequence is invalid. Previously handled sequences are skipped for that run. A sequence is committed after display so interruption during a pre-roll does not skip an unseen claim. Extra envelope fields, data wrappers, timing fields and alternative speech keys are invalid. Lines must fit within 1 MiB.

## All 14 event types

The four speaker actors are chief (Yoko), fundamental (Theo), technical (Iris) and news (Remy). The other two actors are user and controller. Actors are case-sensitive. Jev and Desk are presentation labels.

| Type | Allowed actor | Payload and visible effect |
| --- | --- | --- |
| run_started | controller | ticker, goal, caps with calls, rounds and human. Initializes the header and meter limits without a transcript row. |
| fetch_done | controller | connector, status, entries. Adds up to 200 evidence records. ok is silent. no_data and failed each add one Desk line. |
| model_call | Any speaker | step, bundle, purpose, usage. Updates the meters silently. |
| question | chief | text, optional source. Yoko assigns. |
| report | Any speaker | text, optional source. Research pose for specialists, then speaker scene. |
| answer | Any speaker | text, optional source. Speaker scene. |
| verification | controller | visor, results, optional origin. One report symbol and one log row per claim. |
| interjection | user | text. A You row. |
| paused | controller | Optional text. Desk pause notice. When the response closes, wait for Resume log or a question. |
| resumed | controller | reason is user or rate_limited. Desk says “Run resumed.” |
| cap_hit | controller | cap is model_calls, rounds or questions. Optional text. Fills that meter and adds one Desk line. |
| verdict | chief | See below. Opens the verdict panel and continues reading. |
| run_failed | controller | Optional text. Terminal Desk error. |
| run_finished | controller | calls, tokens_in, tokens_out and cost_usd. Each must be present and may be null. Shows available totals without a speech row. Terminal. |

The page never estimates usage from events. model_call.step is round1, repair, round2, verdict or human. bundle is an array of evidence IDs. purpose is a nonempty string. usage contains the absolute nonnegative integer counters model_calls, rounds and questions. They correspond to caps.calls, caps.rounds and caps.human respectively. A final non-null calls count updates the model meter.

Both terminal events stop the reader and hide Resume. EOF after an ordinary event triggers polling from the committed cursor. A malformed event, illegal actor/type pair or bad verification stops playback with a Desk error and no retry. Network errors and HTTP 5xx on the event reader permit manual Resume. Reading time, the 800 ms research pose and 900 ms blank verification visor are local.

## Evidence

```json
{"connector":"Filing","status":"ok","entries":[{"id":"E12","fact":"Q2 revenue reached $48 million.","value":48,"unit":"USD millions","period":"2026 Q2","source":"Aster filing","source_tier":"Primary","locator":"p4","url":null,"derived_from":[]}]}
```

Use E followed by digits for IDs. id, fact and source are required. Supply the remaining fields when available. derived_from is an array of IDs or null. A bracketed reference such as [E12] opens the source details. A missing reference stays text until fetched. A result with an evidence_id updates the corresponding check status. No verification is inferred from a number or a citation count.

## Verification

```json
{"visor":"cross","results":[{"claim_id":"A","code":null,"route":"Yoko","reportTo":"Yoko"},{"claim_id":"B","evidence_id":"E13","code":"wrong_period","route":"Theo","reportTo":"Yoko"},{"claim_id":"C","code":null,"route":"Yoko","reportTo":"Yoko"}]}
```

Send one event per report. results must be nonempty. Every result requires code. Only JSON null means Pass. A lower-case snake-case code yields the fixed text Fail followed by a colon, space and the known code. Known codes are missing_id, out_of_bundle, wrong_value, wrong_unit, wrong_fact, wrong_period, uncited_number and advice. Other well-formed codes yield “Fail: unknown”. Missing, empty, prose or non-string non-null codes are invalid.

The stored visor must be tick when all codes are null and cross otherwise. Optional per-result verdict and visor fields must agree exactly. No server prose is rendered as Jev speech. Optional claim_id, evidence_id, route, submittedBy, reportTo and origin are metadata. Send the failure to submittedBy, defaulting to Yoko. Origin is agent or user_supplied. A private user check never updates the evidence check state or generates proof or confidence.

## Verdict

```json
{
  "headline_horizon":"short",
  "horizons":{
    "short":{"direction":"neutral","confidence":"low","why":"Only one trading session is available."},
    "medium":{"direction":"not enough evidence","confidence":null,"why":"No guidance is available."},
    "long":{"direction":"not enough evidence","confidence":null,"why":"Only one quarter is available."}
  },
  "proofs":["E12","E13","E14"],
  "what_flips":"A revised filing.",
  "disagreement":"The chart cannot establish the cause.",
  "citations":{"verified":3,"total":3},
  "confidence_trace":["Only one trading session is available."],
  "disclaimer":"Fictional replay."
}
```

headline_horizon selects the primary row and should match the goal. Each of the three horizons requires direction, confidence and a nonempty why. Direction must be bullish, bearish, neutral or not enough evidence. Confidence must be high, medium, low, null or an empty string. Empty confidence produces no label.

Send exactly three distinct unbracketed proof IDs. Each must already resolve to a fetched fact. The page displays the fact next to its chip. Exclude user submissions upstream. A verdict tagged origin user_supplied is ignored. Supply verified and total as nonnegative integers with verified no greater than total. A server disclaimer can only supplement the permanent “Research only, not financial advice.” line.

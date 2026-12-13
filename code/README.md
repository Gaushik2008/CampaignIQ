# CampaignIQ

Use Python 3.10 or 3.11. Keep this directory named `code/` alongside the supplied `dataset/`. Run the commands from their parent directory.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r code/requirements.txt
.venv/bin/python -m unittest discover -s code -v
```

### Reproduce the submitted CSV offline

From the extracted archive, run `.venv/bin/python code/main.py --replay`. This recalculates each plan using the supplied inputs and genuine model responses in the scored traces. The client matches the prompt, settings and media by request hash. Replay makes no API calls and leaves traces and response journals unchanged. It fails on missing responses or a changed plan. Evaluation and usage reports cover the original scored run.

### Live inference

Set NVIDIA_API_KEY in the environment or the ignored repository .env file. The template code/.env.example shows optional model IDs, requests per minute and worker count. Choose an instruction model that accepts JSON requests and a vision model that accepts image_url data URLs and JSON Schema structured output. The vision model also writes the final client explanation. Both IDs must be present in NVIDIA's live catalog. The live run began with nvidia/nemotron-3.5-lightning-30b-a3b for tool calls and nvidia/nemotron-3.5-super-vl-120b-a12b for vision and final decisions. After recurring throttling on Lightning, requests used Super VL for both roles. The remaining tool calls were split back onto Lightning when Super VL also throttled. Matching tool checkpoints retain their original model and measured usage across these two configurations. The current default uses Super VL for both roles. The API must accept the selected models for your account. Each case sends request text, brief, scoped records and selected visual evidence to NVIDIA.

Run the sample and scored pipelines with the following commands.

```sh
.venv/bin/python code/main.py --sample
.venv/bin/python code/main.py
```

The second command generates output.csv, code/traces/*.json, code/evaluation/evaluation.md and code/evaluation/usage_report.md. It validates the CSV before replacing output.csv. To recheck an existing scored run, use `.venv/bin/python code/evaluation/main.py`. Sample output and traces stay under .cache. The test suite compares the numerical planner against worked rows, citations and completed arm IDs. It uses temporary mocked transport for HTTP behavior and never submits test responses.

## Decision process

The agent requests the case, selects media, requests calculations, identifies unsupported placements and writes the decision. SQLite connections are read-only. Historical evidence is filtered by publication and effective dates. Only named or explicitly referenced peer examples from the campaign can enter shared peer context. Peers cannot receive spend. Revisions replace previous snapshots and rates pool counts. The allocator applies caps and signed terms, enumerates overlapping package choices, and prices future experiments against the rollout balance.

Vision input uses original video presentation timestamps and local stills. Frames sample the recorded windows or the opening and ending where no window exists. Brief events between frames and audio may be missed. Completed comparisons retain assigned IDs and avoid pooling incompatible or overlapping treatment batches. The language model reviews assignment notes, cue requirements, controls and possible confounding.

The evaluator reads the emitted CSV, source records and traces. It recomputes historical metrics, limits, reconciliation and membership, checks citations and compares allocations and quoted test terms to tool results. Some checks reuse retrieval, booking and pricing logic. Automated checks cannot independently establish visual truth, interpret every free-text exception or guarantee causal reasoning. Review those claims in traces before submission.

## Reproduction and usage

The client uses temperature zero. Provider routing and revisions can still change answers. Rerun the same command after interruption. Content hashes reuse successful prompts and image analyses under .cache/scored or .cache/sample. Move the corresponding cache aside to force fresh calls. Each trace records the final execution with cache flags. Local JSONL journals also retain attempts. Use fresh caches for a measured full run. A case uses four language calls plus selected vision requests before retries. The report counts unique model response IDs including validation retries. The scored journals preserve prior validation responses and transport failures across retries. Calls interrupted before the provider returned usage may incur additional charges. Missing token counts are unavailable. Set NIM_USD_PER_MILLION to a JSON object mapping each exact model ID to an array of input and output prices per million tokens when verified account rates are available. Otherwise cost is reported as unavailable.

## Packaging

After a successful scored evaluation run `python3 code/package.py`. The script requires 500 traces, checks the output again, and builds code.zip from an explicit file list. Move any earlier archive aside first. Supply the original inputs separately when reproducing from the ZIP. Follow the repository's agent_trace_instructions.md after closing the development session for transcript export and review.

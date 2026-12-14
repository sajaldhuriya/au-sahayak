# Step 4 | AU Sahayak observability

Run from backend in PowerShell. The offline check compares repeated synthetic graph fixtures with tracing off and on, including simulated failures. It measures instrumentation behavior only.

```powershell
.\.venv\Scripts\python.exe -B -m evaluation.observability.checks
```

For a single fixed public question through the graph, start Qdrant and configure the normal model credentials. This command uses real provider calls and can incur charges. It bypasses the HTTP session layer.

```powershell
.\.venv\Scripts\python.exe -B -m evaluation.observability.probe
```

Open report/timeline.html inside the printed run directory under data/evaluation/00_observability/runs. Expand a turn and inspect outcomes for routing, model usage, candidate ranks and final evidence. Nested timings overlap. Only trusted synthetic evaluation turns enable text capture and extra diagnostic retrieval calls. Keep all trace files private. Never pass real customer data as a synthetic case.

## Local API

Set AU_TRACE_MODE to development or production before starting the backend to record metadata locally. The default is off unless AU_TRACE=1. Public requests cannot opt into synthetic capture. Build an offline report from a daily file using a new output directory each time.

```powershell
$file = Get-ChildItem ..\run-logs\traces\*.jsonl | Sort-Object LastWriteTime -Descending | Select-Object -First 1
$out = "..\data\evaluation\00_observability\reports\$(Get-Date -Format yyyyMMddHHmmss)"
.\.venv\Scripts\python.exe -B -m evaluation.observability.analysis $file.FullName $out
```

Usage comes from model callbacks. Missing data is unknown. Cost estimates exclude tool fees and depend on model rates in app/observability.py. Check [120B](https://console.groq.com/docs/model/openai/gpt-oss-120b) and [20B](https://console.groq.com/docs/model/openai/gpt-oss-20b) pricing before budgeting.

External export defaults to off. Install observability-requirements.txt separately if needed. AU_TRACE_EXPORT=otel requires an application-configured tracer provider. AU_TRACE_EXPORT=logfire sends span metadata to Pydantic Logfire with your configured credentials. Enable only for approved destinations. Limit access and manage retention of local logs separately.

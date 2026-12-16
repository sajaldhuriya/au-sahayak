# AU Sahayak project guidance

## RAG improvements
- Treat failing questions as diagnostic evidence. Identify the failing stage before changing behavior.
- Improve general ingestion, indexing, retrieval, context selection, prompt design, model choice, grounding or evaluation. Avoid product-specific answers, special cases for individual questions, hand-written fact tables and evaluation-label lookups.
- Derive bank facts, links, dates, amounts and eligibility from verified retrieved evidence. Keep privacy, safety, access control and explicit ticket consent enforced independently.
- Keep prompts versioned. When comparing prompts, hold the index and evaluation settings fixed. Use separate questions to check generalization. Separate Groq failures and offline fallbacks from model results.
- Keep V1 and V2 isolated. Switch the active index only when requested.

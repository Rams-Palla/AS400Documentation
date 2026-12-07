# AS400 documentation architecture

- Preserve A1 (Program Analyst), A2 (Data & Integration), and A3 (Documentation) on Azure OpenAI `gpt-5-mini`. Preserve A4 (Evidence Reviewer) on Azure OpenAI `gpt-5.1`.
- Keep ingestion, discovery, citation checks, document assembly, and publishing deterministic. Preserve the existing CLI, versioned review gates, and the separation between direct Azure execution and offline deterministic validation.
- Changing the model assignments, agent responsibilities, or deterministic processing boundaries requires the user's explicit approval. Keep fixed deployment routing and its regression test in place. Direct inference uses the configured model endpoint and inference credential.

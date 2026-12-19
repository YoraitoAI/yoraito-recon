# How the AI assistant works

The assistant is the chat button at the bottom right of Yoraito Recon. It answers questions about **your reconciliation**, about **how the
app works**, and about **finance in general**. It only *reads*: it cannot match, resolve, approve or change anything.

## The short version

A question is answered from three places, in this order of trust:

| Source | What it is | Used for |
|---|---|---|
| **Snapshot** | A short summary of your current results, built fresh for every question | "Summarize this", "how many are open?" |
| **Help excerpts** (retrieval) | The sections of [`knowledge/help.md`](../src/yoraito_recon/knowledge/help.md) that best match the question | "What does *Date too far apart* mean?", "How do I approve a run?" |
| **Tools** (lookups in your data) | Read-only functions the model may call: open items, transactions, matches, checks, saved runs | "What happened to INV-1001?", "Anything from Acme?" |

Anything else the model says comes from its general knowledge (finance questions). Under every answer the chat shows **Based on: …** so you
can see which of the three were used, and a note if a figure in the answer was found nowhere in your data.

## What happens when a user asks a question

```mermaid
sequenceDiagram
    participant U as User (chat panel)
    participant S as Server (/api/chat)
    participant K as Help search
    participant M as AI model (OpenRouter)
    participant T as Data tools
    U->>S: conversation so far + chosen model
    S->>S: 1. checks: model allowed? too many requests? keep last 12 messages
    S->>K: 2. find help sections for the question
    K-->>S: up to 3 excerpts (or none)
    S->>S: 3. build the snapshot of your results
    S->>M: 4. instructions + help excerpts + snapshot + conversation + tool list
    loop at most 4 rounds
        M-->>S: "call list_open_items(limit=1)"
        S->>T: run it (read-only)
        T-->>S: small JSON result
        S->>M: the result
    end
    M-->>S: final answer
    S->>S: 5. check every amount in the answer against what the model was shown
    S-->>U: answer + "Based on: …" + figures to double-check
```

In plain steps:

1. **You type a question** and press Send. The browser posts the conversation to `/api/chat` ([`app.js`](../src/yoraito_recon/web/static/app.js), `chatSend`).
2. **The server checks the request** ([`chat.py`](../src/yoraito_recon/chat.py), `reply`): the model you picked must be on the server's allow-list,
   the server-wide rate limit must not be exceeded, and only the last 12 messages (4,000 characters each) are kept.
3. **It looks up help.** [`knowledge.py`](../src/yoraito_recon/knowledge.py) ranks the sections of `help.md` against your question (BM25
   keyword search, no external service) and keeps the best three. A short follow-up such as "and reject?" borrows words from your previous
   question. A general finance question ("what is accrual accounting?") matches nothing, so no excerpts are added.
4. **It builds the snapshot** (`build_context`): files and row counts, reconciled rate, reliability checks, sign-off status, open items by
   type and age, the 15 largest open items, saved runs, recent activity. It comes from the same code as the Dashboard.
5. **It asks the model**, once, with: the instructions, the help excerpts, the snapshot, the conversation and the list of tools.
6. **The model may call tools** ([`chat_tools.py`](../src/yoraito_recon/chat_tools.py)). If it needs something specific, it replies with a tool
   call instead of text; the server runs it, trims the result to 6,000 characters and sends it back. This repeats at most four times; on the
   last round tools are withheld so the model must answer.
7. **The figure check runs.** Every amount-like number in the answer (`1,234.50`, `4800`; years and percentages are ignored) is compared with
   everything the model was shown: the snapshot, the help text, the tool results and your own messages. Numbers found nowhere are returned as
   `unverified` and shown as "Check these figures, they are not in your data (they may be calculated)".
8. **The answer is shown** as plain text (never HTML) with the "Based on" line.

## The tools

| Tool | Answers questions like | Notes |
|---|---|---|
| `list_open_items` | "What is open?", "largest open items", "open items in the bank file" | filters: file, kind, status, minimum amount, sort, limit (max 25) |
| `search_transactions` | "What happened to INV-1001?", "anything from Acme?", "the 4,800 payment" | searches reference, name, description and amount; says matched or open |
| `get_match_groups` | "How was this paid?", "show the partial matches" | filter by type or text; members and confidence |
| `get_checks` | "Why is sign-off blocked?" | every reliability check with its evidence; whether the gate is open |
| `list_saved_runs` | "How did last month go?" | History with reconciled rate, open count, sign-off status |
| `search_help` | "How does the app handle batches?" | the same search as step 3, if the model wants a second look |

Every tool reads through the same functions as the Dashboard, returns a small JSON object and has **no write path**; a test counts the rows in
every table before and after running all of them. A bad call comes back as `{"error": …}` so the model can correct itself.

## Is this RAG? Is it MCP? Is it evaluated?

- **RAG (retrieval-augmented generation): yes, in two forms.** *Help excerpts* are classic RAG over the project's own documentation, using a
  keyword index instead of embeddings (no vector database, works offline and inside the desktop installer). *Tools* are retrieval over
  your live data, on demand, so the model never receives your whole database.
- **MCP: not in the chat, but it exists next to it.** The repo ships an MCP server (`yoraito-recon-mcp`) so *outside* agents such as Claude
  Desktop can drive Yoraito Recon. The in-app chat calls the same underlying functions directly inside the app, which needs no extra process,
  port or protocol. If you want one set of tool definitions for both, the functions in `chat_tools.py` are the place to share.
- **Evaluation: yes, in two layers.**
  - *Deterministic tests (run on every change):* [`test_chat_rag.py`](../tests/test_chat_rag.py) asks 24 real questions and checks the right help section
    is found, and that the help text still agrees with the app (presets, defaults, exception names);
    [`test_chat_tools.py`](../tests/test_chat_tools.py) checks every tool against the engine's own results, its limits and that it is read-only;
    [`test_chat.py`](../tests/test_chat.py) runs the whole tool loop against a faked provider.
  - *Live scoring of the model (run when you change the prompt, the model or the tools):* `python -m yoraito_recon.chat_eval` asks ten questions
    with known answers against your configured provider and scores **facts**, **tools**, **grounded** and **honest** (see the file header).
    The expected answers are computed from the engine, never typed in.

## Setting it up

The server owner sets these once (in a `.env` file next to `run-local.ps1`, or in the environment); users never see them:

```
OPENROUTER_API_KEY=sk-or-...
OPENROUTER_MODEL=openai/gpt-4o-mini                 # required: the model the assistant uses by default
OPENROUTER_MODELS=openai/gpt-4o-mini,google/gemini-2.5-flash   # optional: other models users may pick
YORAITO_AI_RATE_LIMIT=30                            # optional: chat requests per minute for the whole server
```

**Both `OPENROUTER_API_KEY` and `OPENROUTER_MODEL` are needed.** With only the key, AI stays off, because the app has no default model on purpose.
Restart the app after changing the file. Use a model that supports **tool calling** (most current OpenAI, Anthropic and Google models do). If a
model refuses tools, the assistant still answers, but only from the snapshot and the help excerpts, and cannot look up individual items.

Without a server key, a user can still open *AI settings* and use their own provider (Ollama, OpenAI, Anthropic, OpenRouter). Tool lookups work
with OpenAI-compatible providers (OpenRouter, OpenAI, Ollama with a tool-capable model); **Anthropic** answers without tools for now.

## What leaves the computer

When AI is on, each question sends to the provider: your messages, the snapshot, any help excerpts and any tool results. It does **not** send the
raw files or the rest of the database. With Ollama on the same computer nothing leaves it. The key never reaches the browser.

## Limits to know

- It sees the **15 largest open items** in the snapshot; for anything else it must call a tool, and a tool result is capped at 25 rows.
- The figure check is a safety net, not a proof: a correctly *calculated* total is flagged too ("may be calculated"), and a wrong figure that happens
  to equal another number in the data is not caught. Check important numbers against the Dashboard or the Excel sheet.
- It is as good as the model you choose. After switching models, run `python -m yoraito_recon.chat_eval`.
- Tax, legal and regulatory answers are general guidance only.

## Changing it

| I want to… | Change |
|---|---|
| teach it something about the app | add or edit a section in [`knowledge/help.md`](../src/yoraito_recon/knowledge/help.md) (a `## ` heading plus a short paragraph that uses the words users use), then run `pytest tests/test_chat_rag.py`; add the question to `GOLDEN` |
| let it look something else up | add a spec to `TOOLS` and a `_t_<name>` method to `Toolbox` in `chat_tools.py`, a label in `TOOL_LABELS`, and a test; keep it read-only |
| change its tone or rules | `SYSTEM_PROMPT` in `chat.py`, then run `python -m yoraito_recon.chat_eval` |
| add an eval question | `build_cases` in `chat_eval.py`; derive the expected answer from the engine's results |
| change what is in the snapshot | `build_context` in `chat.py` (keep it small: it is sent with every question) |

## Troubleshooting

| You see | Reason |
|---|---|
| "AI is off" after setting the key | `OPENROUTER_MODEL` is missing, or the app was not restarted |
| "HTTP 401 … Missing Authentication header" | the key is wrong or has a typo |
| "HTTP 402 …" | the OpenRouter account has no credit |
| answers never mention specific items | the model does not support tool calling; pick another from `OPENROUTER_MODELS` |
| "The assistant is busy" | more than `YORAITO_AI_RATE_LIMIT` requests in a minute |
| a figure is flagged but looks right | it is probably a sum the model calculated; verify it |

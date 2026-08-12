# Aliyun RAM Sub-Account Keys — What an Operator Key Can and Cannot Do

**Research date:** 2026 (sources verified via web search on official Aliyun domains)
**Scope:** RAM sub-account (RAM user) AccessKeys vs. Alibaba Cloud Model Studio (DashScope) API keys — what each is for, which models an operator key unlocks, and what an IDE app needs.

---

## 1. Executive summary

| Purpose | Credential | Where it is created | Used to call |
|---|---|---|---|
| Poll **spend / balance** for margin math | RAM user **AccessKey pair** (`AccessKeyId` + `AccessKeySecret`) | RAM console (or `CreateAccessKey` API) | Alibaba Cloud **BSS OpenAPI** (`QueryAccountBalance`, `QueryInstanceBill`, `QueryBillOverview`, …) |
| Call **LLM models** (Qwen, DeepSeek, Kimi, GLM, …) | Model Studio (DashScope) **API key** (`sk-…`) | Model Studio console → API Key page | DashScope / Model Studio inference API (OpenAI-compatible) |

**These are two different credentials. One key cannot do both.** A RAM AccessKey is a signed-request credential for the Alibaba Cloud OpenAPI ecosystem; a Model Studio API key is a Bearer token for the model-inference HTTP API. They are not interchangeable (see §4).

---

## 2. Official documentation links

### (a) Creating a RAM sub-account / RAM user
- Create a RAM user (console walkthrough): <https://www.alibabacloud.com/help/en/ram/user-guide/create-a-ram-user>
- What is a RAM user / RAM user overview: <https://www.alibabacloud.com/help/en/ram/user-guide/overview-of-ram-users>
- Create and authorize a RAM user (product overview): <https://www.alibabacloud.com/help/en/ram/product-overview/create-and-authorize-a-ram-user>
- Create a RAM user as an account administrator: <https://www.alibabacloud.com/help/en/ram/create-admin-user>
- RAM product home: <https://www.alibabacloud.com/help/en/ram>

### (b) Generating an AccessKey pair for that RAM user
- Create an AccessKey pair for a RAM user: <https://www.alibabacloud.com/help/en/ram/user-guide/create-an-accesskey-pair>
- Quick start: create, use, and clean up AccessKey pairs for programmatic calls (recommends STS tokens as the more secure alternative): <https://help.aliyun.com/en/ram/product-overview/quick-start-create-and-use-accesskey-pairs-for-programmatic-calls>
- Use the AccessKey pair of a RAM user to initiate requests (OSS example of the signing model): <https://www.alibabacloud.com/help/en/oss/developer-reference/use-the-accesskey-pair-of-a-ram-user-to-initiate-a-request>

### (c) Granting read-only billing access (BSS)
- **`AliyunBSSReadOnlyAccess`** system policy (official policy page; defines read-only access to Expenses and Costs / BSS, actions include `bss:Describe`, `bssapi:Describe`, `bssapi:Query`, …): <https://help.aliyun.com/zh/ram/developer-reference/aliyunbssreadonlyaccess>
  - (English mirror of system-policy pages follows the pattern `https://help.aliyun.com/en/ram/developer-reference/<policyname>`; e.g. the sibling policy `AliyunBSSRenewReadOnlyAccess` is published at <https://www.alibabacloud.com/help/en/ram/developer-reference/aliyunbssrenewreadonlyaccess>.)
- RAM authorization model for BSS OpenAPI (policy structure, `Action` elements for billing APIs): <https://help.aliyun.com/en/user-center/developer-reference/api-bssopenapi-2017-12-14-ram>
- What is BSS OpenAPI (BOA) — programmatic billing management: <https://www.alibabacloud.com/help/doc-detail/118883.html>
- API overview — transactions and bills (lists `QueryAccountBalance`, `QueryAccountTransactions`, bill queries): <https://www.alibabacloud.com/help/en/user-center/developer-reference/api-overview-1>
- `QueryAccountBalance` API reference, incl. its **RAM authorization** section (which `Action` to grant a RAM user): <https://help.aliyun.com/en/user-center/developer-reference/api-bssopenapi-2017-12-14-queryaccountbalance>
- Deny-by-default note: a RAM identity has no permissions until the account administrator grants a policy — see the billing policy list (`AliyunBSSReadOnlyAccess`, `AliyunBSSOrderAccess`, `AliyunBSSFullAccess`, …): <https://help.aliyun.com/zh/user-center/ram-policies-for-billing-management>

### (d) Aliyun Model Studio (DashScope) API key setup for model inference
- Obtain an API key (Model Studio console → API Key page → Create API key): <https://www.alibabacloud.com/help/en/model-studio/get-api-key>
- Make your first API call to Qwen (activate service → get key → call): <https://www.alibabacloud.com/help/en/model-studio/first-api-call-to-qwen>
- What is Alibaba Cloud Model Studio (one-stop model service; Qwen + third-party DeepSeek, Kimi, GLM): <https://help.aliyun.com/en/model-studio/what-is-model-studio>
- Model Studio workspace permission management (grant a RAM user permission to create/view API keys in a workspace): <https://www.alibabacloud.com/help/en/model-studio/permission-management-overview>
- Base URLs by region and plan (legacy DashScope domain, workspace-dedicated domain, trial domain): <https://help.aliyun.com/en/model-studio/base-url>
- OpenAI-compatible interface (base URL + `Authorization: Bearer <API key>` usage): <https://www.alibabacloud.com/help/en/model-studio/compatibility-of-openai-with-dashscope>

---

## 3. Model access: what an operator key unlocks

A Model Studio **API key** unlocks every model deployed in the workspaces the key belongs to. The authoritative, up-to-date enumeration is the **ListModels API** (`GET /api/v1/models` on the DashScope/Model Studio endpoint): <https://help.aliyun.com/en/model-studio/list-models> — it returns the full catalog (e.g., 168 models at last check) with exact `model` IDs, features, and prices. The human-readable catalog is the **"Supported models and capabilities overview"** page: <https://www.alibabacloud.com/help/en/model-studio/models>, with pricing per model ID at <https://www.alibabacloud.com/help/en/model-studio/model-pricing>.

Exact model IDs (verified in official pages; availability varies by region/workspace — always re-check with ListModels):

| Category | Model IDs (as used in API calls) | Notes / source |
|---|---|---|
| Qwen flagship text (stable aliases) | `qwen-max`, `qwen-plus`, `qwen-turbo`, `qwen-flash` | "Most capable to most cost-effective" tiering on the models overview page; stable aliases that track the latest version (e.g. `qwen-max-2025-01-25` was the Qwen2.5-Max API name — Qwen blog <https://qwenlm.github.io/blog/qwen2.5-max>) |
| Qwen3 closed-source text | `qwen3-max`, `qwen3-plus`, `qwen3-turbo`, `qwen3-flash` | `qwen3-max` confirmed via the ListModels example payload (<https://help.aliyun.com/en/model-studio/list-models>) |
| Qwen3.5 / 3.6 / 3.7 / 3.8 series | `qwen3.5-plus`, `qwen3.6-plus`, `qwen3.6-flash`, `qwen3.7-plus`, `qwen3.7-max`, `qwen3.8-max`, … | Coding-plan & token-plan model lists on official pages: <https://help.aliyun.com/en/model-studio/qwen-code>; Qwen Code provider docs <https://qwenlm.github.io/qwen-code-docs/en/users/configuration/model-providers> |
| Qwen open-weight text | `qwen3-235b-a22b-instruct`, `qwen3-32b`, `qwen3-14b`, `qwen3-30b-a3b-instruct`, `qwen2.5-72b-instruct`, `qwen2.5-32b-instruct`, `qwen2.5-14b-instruct`, `qwen2.5-7b-instruct`, … | Open-source Qwen models hosted on Model Studio; see the models overview page and ListModels API |
| Qwen reasoning | `qwq-32b` | Reasoning-focused open model (Qwen/QwQ family, <https://qwen.ai/blog?id=qwq-32b>); listed on the models overview page |
| Qwen coding | `qwen3-coder-480b-a35b-instruct`, `qwen3-coder-30b-a3b-instruct`, `qwen3-coder-plus`, `qwen3-coder-next` | Pricing table (US Virginia): <https://www.alibabacloud.com/help/en/model-studio/model-pricing>; Qwen Code docs |
| Qwen vision / multimodal | `qwen-vl-max`, `qwen-vl-plus`, `qwen3-vl-235b-a22b-instruct`, `qwen3-vl-235b-a22b-thinking`, `qwen3-vl-32b-thinking`, `qwen3-vl-plus`, `qwen3-vl-flash`, `qwen-omni-turbo`, `qwen-omni-turbo-realtime` | Vision & pricing pages: <https://www.alibabacloud.com/help/en/model-studio/vision>, <https://www.alibabacloud.com/help/en/model-studio/model-pricing>; `qwen-vl-max` version updates: <https://www.alibabacloud.com/en/notice/model_studio_update_of_qwen_vlmax_4de> |
| Qwen audio / speech | `qwen-audio-*`, `qwen3-asr-flash`, `qwen3-tts-flash-realtime`, `qwen3-omni-flash-realtime`, `qwen3.5-livetranslate-flash-realtime` | Speech/audio models on Model Studio; mirrored in this repo's audio pricing table (`model_harness/audio/pricing.py:60-99`) |
| Qwen image / video | `qwen-image-max`, `qwen-image-edit-plus`, Wan series (`wan2.1-*`, …) | Image generation via DashScope service API (`model_harness/tools/ported/imagegen.py:35-36`); Wan video models listed on the Model Studio landing page <https://modelstudio.alibabacloud.com> |
| Third-party: **DeepSeek** | `deepseek-v3`, `deepseek-v3.1`, `deepseek-r1`, `deepseek-v4-pro`, `deepseek-v4-flash-0731`, … | DeepSeek integration on Model Studio: <https://www.alibabacloud.com/help/en/model-studio/deepseek-api>; token-plan list: <https://help.aliyun.com/en/model-studio/qwen-code> |
| Third-party: **Kimi (Moonshot)** | `kimi-k2.5`, … | Kimi integration on Model Studio: <https://www.alibabacloud.com/help/en/model-studio/kimi-api> |
| Third-party: **GLM (Zhipu)** | `glm-5.2`, `glm-5`, `glm-4.7`, … | Listed under Model Studio third-party models (<https://help.aliyun.com/en/model-studio/what-is-model-studio>) and coding-plan model lists |
| Third-party: **Meta Llama, Mistral, MiniMax, etc.** | `meta-llama/…` (Llama 3.1/3.2 hosted), `MiniMax-M2.5`, `MiniMax-M3`, … | Model Studio supports open third-party models (Llama 3 announcement: <https://www.alibabacloud.com/blog/alibaba-clouds-model-studio-supports-llama3-models_601116>); exact hosted IDs via ListModels |

> **Important:** a RAM AccessKey does **not** unlock any of these models by itself. Model inference is authenticated with the Model Studio API key (see §4). The key's effective model list = the models deployed in the workspaces that key belongs to; a RAM user who is a member of a workspace can hold API keys for exactly that workspace's models (<https://www.alibabacloud.com/help/en/model-studio/get-api-key>, <https://www.alibabacloud.com/help/en/model-studio/permission-management-overview>).

---

## 4. Clarifying the misconception: billing AccessKey vs. inference API key

### The two credentials are different things

1. **RAM sub-account AccessKey (for billing)**
   - A pair of strings: `AccessKeyId` + `AccessKeySecret`.
   - Created in the **RAM console** (or via the RAM `CreateAccessKey` API) for a RAM user.
   - Authenticates to **Alibaba Cloud OpenAPI** services (BSS, RAM, ECS, OSS, …) via **signed requests** (RPC/REST signatures, STS-supported). It is the standard programmatic identity for cloud-service APIs.
   - With **read-only billing permission** (`AliyunBSSReadOnlyAccess` or a scoped custom policy), it can call BSS OpenAPI such as `QueryAccountBalance` (balance) and `QueryInstanceBill` / `QueryBillOverview` / `DescribeInstanceBill` (spend) — exactly what margin math needs: poll spend/balance.
   - Sources: <https://www.alibabacloud.com/help/en/ram/user-guide/create-an-accesskey-pair>, <https://help.aliyun.com/zh/ram/developer-reference/aliyunbssreadonlyaccess>, <https://help.aliyun.com/en/user-center/developer-reference/api-bssopenapi-2017-12-14-queryaccountbalance>

2. **Model Studio (DashScope) API key (for inference)**
   - A single Bearer token, conventionally `sk-…`.
   - Created in the **Model Studio console → API Key page** (a RAM user who has joined the workspace may create/view API keys there — but the resulting token is still a *Model Studio API key*, not the RAM AccessKey).
   - Authenticates to the **model-inference HTTP API** via `Authorization: Bearer <key>` on the DashScope/Model Studio endpoint (OpenAI-compatible or native).
   - It cannot call BSS OpenAPI, and it is not a RAM credential.
   - Sources: <https://www.alibabacloud.com/help/en/model-studio/get-api-key>, <https://www.alibabacloud.com/help/en/model-studio/compatibility-of-openai-with-dashscope>, <https://www.alibabacloud.com/help/en/model-studio/permission-management-overview>

### Can one key do both? **No — two separate keys are required.**

- A **RAM AccessKey cannot authenticate to the DashScope model API** (the model API expects a Bearer `sk-…` token, not an AccessKey/Secret pair with Alibaba signing).
- A **Model Studio API key cannot call BSS OpenAPI** (billing APIs require signed requests with a RAM/root AccessKey).
- The only overlap is at the **identity layer**: the *same RAM user* can own both credentials — an AccessKey for BSS polling and a workspace-membership that lets it mint a Model Studio API key. The credentials themselves remain distinct and non-interchangeable.

### Correct minimal-permission setup

| Purpose | Identity | Credential | Policy (least privilege) | APIs |
|---|---|---|---|---|
| Poll spend/balance (margin math) | RAM user (sub-account) | AccessKey pair | `AliyunBSSReadOnlyAccess` (system policy) — or a custom policy restricted to the needed `bss:Describe*` / `bssapi:Query*` actions; **no** `AliyunBSSFullAccess`, **no** `AdministratorAccess` | `QueryAccountBalance`, `QueryInstanceBill`, `QueryBillOverview` (BSS OpenAPI, version `2017-12-14`) |
| Call LLM models from an IDE/harness | Any Alibaba Cloud account (or RAM user joined to the Model Studio workspace) | Model Studio API key (`sk-…`) | Workspace-level: grant only "API key" + model-call permissions in the workspace permission settings; the key itself needs **no RAM policy** | DashScope/Model Studio inference API (OpenAI-compatible `/compatible-mode/v1` or native `/api/v1`) |

Sources for the policy details: <https://help.aliyun.com/zh/ram/developer-reference/aliyunbssreadonlyaccess>, <https://help.aliyun.com/en/user-center/developer-reference/api-bssopenapi-2017-12-14-ram>, <https://help.aliyun.com/zh/user-center/ram-policies-for-billing-management>, <https://www.alibabacloud.com/help/en/model-studio/permission-management-overview>.

> **One nuance (Coding Plan / Token Plan):** Alibaba also sells subscription "Coding Plan / Token Plan" keys (e.g. `BAILIAN_CODING_PLAN_API_KEY`) that authenticate to a dedicated token-plan endpoint (`https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1`) and unlock coding models (Qwen, GLM, Kimi, MiniMax, DeepSeek). These are still **API keys**, not RAM AccessKeys — and are a separate billing surface from pay-as-you-go Model Studio usage. See <https://www.alibabacloud.com/help/en/model-studio/coding-plan> and <https://www.alibabacloud.com/help/en/model-studio/token-plan-team-management>.

---

## 5. IDE integration

**Which key type does an IDE app need to call the models?** The **Model Studio API key** (`sk-…`). The IDE/harness sends it as a Bearer token to the OpenAI-compatible endpoint. The RAM AccessKey is **not** involved in model calls — it is only used (if at all) by the billing-poller component.

**Endpoint / base URL configuration** (OpenAI-compatible chat/completions):

| Environment | Base URL | Notes |
|---|---|---|
| International (Singapore region, `ap-southeast-1`) | `https://dashscope-intl.aliyuncs.com/compatible-mode/v1` | Legacy shared international domain; used by this repo for its Qwen provider (`model_harness/core/config.py:28`; asserted in `tests/test_phase3.py:1924`) |
| Mainland China (Beijing region) | `https://dashscope.aliyuncs.com/compatible-mode/v1` | Domestic DashScope domain |
| Workspace-dedicated (recommended by Alibaba) | `https://<workspace-id>.<region>.maas.aliyuncs.com/compatible-mode/v1` | Per-region production domain; see <https://help.aliyun.com/en/model-studio/base-url> |
| Coding Plan / Token Plan | `https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1` | Subscription endpoint; used for `qwen3.7-max`/`qwen3.8-max`/`glm-5.2`/`deepseek-v4-pro` in this repo (`model_harness/core/config.py:463-485`; `docs/wiki/provider-mesh.md`) |

Minimal OpenAI-compatible call shape (official example): <https://www.alibabacloud.com/help/en/model-studio/compatibility-of-openai-with-dashscope>

```
POST {base_url}/chat/completions
Authorization: Bearer sk-<MODEL_STUDIO_API_KEY>
Content-Type: application/json

{ "model": "qwen-plus", "messages": [ { "role": "user", "content": "Hello" } ] }
```

The same key also works against the native DashScope REST API at `{base_url}/api/v1` (`POST /api/v1/services/aigc/text-generation/generation`, etc.) and the DashScope SDKs — see the DashScope API reference: <https://help.aliyun.com/en/model-studio/qwen-api-via-dashscope>. API keys differ per region (Singapore vs. Beijing keys are not interchangeable) — <https://www.alibabacloud.com/help/en/model-studio/first-api-call-to-qwen>.

---

## 6. Sources (all official)

1. <https://www.alibabacloud.com/help/en/ram/user-guide/create-a-ram-user>
2. <https://www.alibabacloud.com/help/en/ram/user-guide/overview-of-ram-users>
3. <https://www.alibabacloud.com/help/en/ram/product-overview/create-and-authorize-a-ram-user>
4. <https://www.alibabacloud.com/help/en/ram/user-guide/create-an-accesskey-pair>
5. <https://help.aliyun.com/en/ram/product-overview/quick-start-create-and-use-accesskey-pairs-for-programmatic-calls>
6. <https://help.aliyun.com/zh/ram/developer-reference/aliyunbssreadonlyaccess>
7. <https://www.alibabacloud.com/help/en/ram/developer-reference/aliyunbssrenewreadonlyaccess>
8. <https://help.aliyun.com/en/user-center/developer-reference/api-bssopenapi-2017-12-14-ram>
9. <https://www.alibabacloud.com/help/doc-detail/118883.html> (What is BOA)
10. <https://www.alibabacloud.com/help/en/user-center/developer-reference/api-overview-1>
11. <https://help.aliyun.com/en/user-center/developer-reference/api-bssopenapi-2017-12-14-queryaccountbalance>
12. <https://help.aliyun.com/zh/user-center/ram-policies-for-billing-management>
13. <https://www.alibabacloud.com/help/en/model-studio/get-api-key>
14. <https://www.alibabacloud.com/help/en/model-studio/first-api-call-to-qwen>
15. <https://help.aliyun.com/en/model-studio/what-is-model-studio>
16. <https://www.alibabacloud.com/help/en/model-studio/permission-management-overview>
17. <https://help.aliyun.com/en/model-studio/base-url>
18. <https://www.alibabacloud.com/help/en/model-studio/compatibility-of-openai-with-dashscope>
19. <https://help.aliyun.com/en/model-studio/list-models>
20. <https://www.alibabacloud.com/help/en/model-studio/models>
21. <https://www.alibabacloud.com/help/en/model-studio/model-pricing>
22. <https://www.alibabacloud.com/help/en/model-studio/vision>
23. <https://www.alibabacloud.com/help/en/model-studio/deepseek-api>
24. <https://www.alibabacloud.com/help/en/model-studio/kimi-api>
25. <https://help.aliyun.com/en/model-studio/qwen-code>
26. <https://www.alibabacloud.com/help/en/model-studio/coding-plan>
27. <https://www.alibabacloud.com/help/en/model-studio/token-plan-team-management>
28. <https://www.alibabacloud.com/help/en/model-studio/qwen-api-via-dashscope>
29. <https://qwenlm.github.io/blog/qwen2.5-max>
30. <https://qwenlm.github.io/qwen-code-docs/en/users/configuration/model-providers>
31. <https://www.alibabacloud.com/blog/alibaba-clouds-model-studio-supports-llama3-models_601116>
32. <https://www.alibabacloud.com/en/notice/model_studio_update_of_qwen_vlmax_4de>

Repo-local corroboration (file:line):
- `model_harness/core/config.py:28` — Qwen provider base URL `https://dashscope-intl.aliyuncs.com/compatible-mode/v1`
- `model_harness/core/config.py:463-485` — Bailian token-plan endpoint for `qwen3.7-max` / `qwen3.8-max` / `glm-5.2` / `deepseek-v4-pro`
- `model_harness/audio/pricing.py:60-99` — Qwen audio/ASR/TTS model IDs
- `model_harness/tools/ported/imagegen.py:35-36` — `qwen-image-max`, `qwen-image-edit-plus`
- `tests/test_phase3.py:1924` — test asserting the DashScope-intl compatible-mode base URL
- `docs/wiki/provider-mesh.md` — provider mesh doc (endpoints, key env vars, Bailian plan vs direct)

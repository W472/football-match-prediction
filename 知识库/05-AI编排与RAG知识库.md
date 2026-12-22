# AI 编排与 RAG 知识库

本文说明系统 AI 助手的工程化架构：提示词模板工程、意图规划、LangGraph 工作流、并行工具调用、AutoGen 审校、回答质量自检、RAG 知识库检索与引用规则、LangChain 桥接、多模态图片理解与 AI 术语库。

## 编排架构

- 对话入口 `POST /api/ai/chat` 由 `agent_graph.py` 统一编排；支持四种引擎配置（可在「模型配置」里选择）：
  - **LangGraph（默认自动）**：用 `StateGraph` 编排工作流：`plan`（意图规划）→ `retrieve`（RAG 检索）→ `agent`（多步工具调用循环，同一步多个独立工具并行执行）；如配置为 AutoGen 模式还会经过 `review` 节点。
  - **LangGraph + AutoGen 审校**：在 LangGraph 工作流末尾增加一个基于 AutoGen AgentChat `AssistantAgent` 的独立审校智能体，结合本轮分析计划、工具证据与知识库口径核对草稿并输出修订后的最终回答。
  - **经典循环（builtin）**：不依赖 LangGraph 的标准库顺序流程（同样包含意图规划、RAG 检索、并行工具与质量自检），用于环境未安装可选依赖时的兜底。
- 当环境没有安装 `langgraph` / `autogen-agentchat` / `langchain-core` 时，系统会自动回退到标准库实现，核心模型、数据和页面仍可正常使用；安装可选依赖后自动解锁完整工作流。
- **提示词模板工程（`prompt_templates.py`）**：集中管理 10 个提示词模板、5 个分类（Agent 编排、RAG 检索、审校智能体、多模态、AI 术语解释），每个模板带 id / 名称 / 版本 / 分类 / 变量 / 示例值 / 标签；支持 `{变量}` 占位符渲染（`{{` / `}}` 转义、未知变量默认保留、`strict=True` 缺变量抛错）、Token 估算（中文约 1 字 ≈ 1 token、其他 4 字符 ≈ 1 token）、分类列表与关键字搜索。Agent 系统提示词为 `agent_system` v4（`PROMPT_VERSION = "agent-v4"`），分析计划引导、RAG 引用规范、AutoGen 审校、视觉转述、术语解释与 LangChain 问答模板均由其渲染；接口 `GET /api/ai/prompts` 与 `POST /api/ai/prompts/preview` 支持浏览与变量渲染预览。
- **意图规划**：`build_plan(query, context)` 用轻量关键词 / 正则规则加页面对阵上下文，在毫秒级识别 13 类意图（AI 名词解释、模型漂移监控、模型统计评测、模型回测评估、赛前情报与伤停、球员榜单、联赛积分榜、对阵表与赛程、两队横向对比、数据与系统概览、比赛建模分析、模型口径 / 使用说明、球队档案与状态）与通用问答兜底（共 14 个意图），产出 `{intent, label, steps, tools, useRag, source, confidence}`。计划只作为提示词、审校关注点、质量校验与前端展示的引导，模型仍可自主选择工具。
- **并行工具**：`llm_agent.run_agent` 在模型同一步返回多个 `tool_calls` 时，先广播全部 `tool_start`，对相同（工具名, 参数）去重后用线程池（最多 4 并发）并行执行，再按模型返回顺序回填 trace、`tool_end` 与工具消息，缩短多工具查询耗时。
- **质量自检**：回答完成后 `_quality_check` 检查是否为空回答、数据类意图是否调用并成功执行工具、工具失败数、知识意图是否带 `[来源: ...]` 引用、比赛解读是否给出风险提示、是否被截断、审校是否失败等，产出 `{ok, score, intent, issues, checks}`；只在前端给出提示，不改写回答。
- 流式事件在原有 `llm_start` / `tool_start` / `tool_end` / `final` / `error` 基础上扩展 `workflow_start`、`plan`、`rag_start`、`rag_end`、`review_start`、`review_end`、`quality`，上传图片时还会发送 `vision_start` / `vision_end`（视觉模型转述阶段）；`workflow_start` 与 `final` 携带 `plan / intent`，`final` 额外带 `quality`，前端实时展示编排阶段、分析计划、图片转述、质量自检结果。

## RAG、LangChain 与知识库

- 知识库来源包括 `知识库/` 目录下的 8 篇 Markdown / TXT 种子文档（含「AI 名词解释与术语表」，可在页面新增、编辑、删除）以及只读的项目 `README.md`。
- 文档按 Markdown 标题层级分节、段落聚合与长段滑窗切块，保留标题与小节路径用于字段加权；索引持久化到 `数据/RAG索引.json`（索引版本 2），文档变化或版本升级时自动检测并重建。
- 检索为 BM25F 风格纯标准库实现：倒排索引候选召回 + 中文双字 bigram / 英文 / 数字分词（含问句停用词过滤），BM25 基础分叠加标题 / 小节字段加权、查询覆盖率、整句与 2~4 字短语命中加分、领域同义词扩展；返回命中片段、来源标题、小节与分数。
- **LangChain 桥接（`langchain_bridge.py`，可选依赖 `langchain-core>=1.0`，缺失自动降级）**：
  - `FootballKBRetriever(BaseRetriever)`：把本地 `knowledge_base.search`（BM25F）适配为 LangChain Retriever，支持 `top_k` / `min_score` / `doc_id`，返回 `langchain_core.documents.Document`；
  - `retrieve_context(query, top_k=4)`：用 `RunnableLambda` 包装 `knowledge_base.build_context`，供 `agent_graph` 的 retrieve 节点调用，返回结果带 `retriever = "langchain-runnable"`（降级时 `stdlib-fallback`）；
  - `rag_qa(question, context=None)`：LCEL 链 `ChatPromptTemplate.from_template(rag_qa 模板) | RunnableLambda(llm_agent.chat_completion) | StrOutputParser()`，先经 Retriever 检索知识库（或使用传入 context），返回 `{answer, question, context, hits, citations, engine, langchain, version, error, ms}`，`engine` 为 `langchain-lcel` 或 `stdlib-fallback`；
  - `status()` / `prewarm()` 供 `/api/ai/status` 与能力栈展示版本与组件列表。
- 对话时编排器先检索 Top K 知识片段注入系统提示（`[知识库资料 n]` 编号），模型回答方法论、口径、使用说明类问题时应优先依据知识片段，并用 `[来源: 标题]` 标注引用；涉及实时数据（比分、概率、积分榜、伤停、回测指标）仍必须以本地工具返回为准。
- Agent 注册了 `search_knowledge_base` 工具，模型可在需要时主动深入检索知识库；当前共 15 个本地工具，新增第 15 个 `explain_ai_term`（查询 AI 术语库，按术语名 / 别名 / 关键词 / 分类返回结构化解释）以及 `get_model_performance` 模型回测评估、`get_model_benchmark` 统计显著性评测与 `get_model_drift` 漂移监控工具。

## 多模态与 AI 术语库

- **多模态图片理解（`multimodal.py`）**：
  - 校验：只接受 `data:image/...;base64,...`（PNG / JPEG / WEBP / GIF），一次最多 4 张、单张解码后 ≤ 4MB，解码后校验 Base64 与文件魔数，拒绝伪造格式；
  - 压缩：可选依赖 Pillow（缺失时跳过压缩不阻塞），最长边超过 1280 或体积超过约 1.5MB 时缩放并转 JPEG（quality 82，透明图铺白底），GIF 不压缩；
  - 转述：用 OpenAI 兼容 `image_url` 多模态消息调用配置的视觉模型（`vision_model`，留空复用主模型），temperature 固定 0.2、`max_tokens` 不超过 900，提示词来自模板 `vision_system` / `vision_caption`；配置 `vision_enabled=false` 可整体关闭图片理解；
  - 注入：`process_images()` 逐张转述、广播 `vision_start` / `vision_end` 事件，单张失败不阻塞其余图片，最终由 `vision_injection` 模板组装上下文并通过 `inject_into_messages()` 附到最后一条 user 消息（「【用户上传了 N 张图片…】… 用户问题：…」）；`/api/ai/chat` 支持可选 `images` 字段，同步模式（`stream:false`）返回精简的 `multimodal` 字段。
- **AI 术语库（`ai_glossary.py`，零依赖可离线）**：内置 57 个 AI / 大模型 / RAG / Agent / LangChain / 多模态 / 微调 / 评测工程化术语、8 个分类；每个术语含中文名、英文名、别名、分类、简明定义、详细说明、「在本系统中的应用」、相关术语；支持分类统计、关键词搜索（术语 / 别名 / 定义 / 系统应用）、精确或模糊解释 `explain_term()`（自动归一「什么是 / 解释一下」等疑问前后缀，找不到抛 `ValueError`）；解释 Markdown 由模板 `glossary_explain` 渲染；知识库文档「08-AI名词解释与术语表」同步收录全部术语，便于 RAG 检索与对话提问。
- **模型评测工具与接口**：`get_model_performance` 调用后端 `model_performance()`，复用时间前向滚动回测并按数据源 / 参数 / 模型版本缓存 10 分钟；同时提供 `GET /api/model/performance?file=&halfLife=&ridge=&maxTests=`，返回命中率、对数损失、校准分桶、相对基准改进与叠加层状态等摘要字段。
- **评测中心接口**：`GET/POST /api/model/benchmark`（Bootstrap 95% 置信区间、Diebold-Mariano 检验、ECE、可靠度与月度稳定性，自动取最早可行回测起点、默认 150 场、缓存 10 分钟）、`GET/POST /api/model/card`（模型卡与参数不确定性）、`GET/POST /api/model/drift`（数据时效 / 分布偏移 / 性能与校准漂移监控）、`GET /api/model/registry` 与 `POST /api/model/registry` / `registry/champion` / `registry/delete`（模型版本与 Champion 治理）；`POST /api/analyze` 额外返回 90% 预测区间 `uncertainty`。评测口径与运维说明见知识库文档「模型评测与运维」。
- **知识库接口**：`GET /api/kb/status`、`GET /api/kb/docs`、`GET /api/kb/doc?id=`、`GET /api/kb/search?q=&k=`、`POST /api/kb/add`、`POST /api/kb/delete`、`POST /api/kb/rebuild`。
- **AI 能力栈接口**：`GET /api/ai/prompts?q=&category=`（提示词模板列表与统计）、`POST /api/ai/prompts/preview`（`id` + `variables` 渲染预览与 Token 估算）、`GET /api/ai/glossary?q=&category=&term=&limit=`（术语搜索与详情）、`POST /api/ai/langchain/rag`（`question` + 可选 `context`，走 LangChain LCEL 检索问答链）、`GET /api/ai/status`（含 `langchain` / `multimodal` / `prompts` / `glossary` / `tools` / `intents` 能力栈字段）。

## 工程化目录与测试

- `knowledge_base.py`：知识库切分、BM25F 检索、上下文拼装、文档 CRUD 与索引持久化（零依赖）。
- `prompt_templates.py`：提示词模板工程：10 个模板 / 5 分类、`{变量}` 安全渲染、Token 估算、分类与搜索（零依赖）。
- `llm_agent.py`：大模型客户端、结构化系统提示词（由模板渲染）与多步 function calling 循环（并行工具执行）；配置含视觉模型与多模态开关。
- `agent_graph.py`：意图规划、LangGraph 工作流与标准库回退流程、RAG 检索（经 `langchain_bridge.retrieve_context`）、质量自检、事件流。
- `autogen_agents.py`：AutoGen 审校适配器（独立智能体模型客户端、分析计划关注点、超时与失败回退）。
- `langchain_bridge.py`：LangChain 桥接：`FootballKBRetriever(BaseRetriever)`、`RunnableLambda` 上下文检索、`rag_qa` LCEL 链与能力状态探测，缺失可降级。
- `multimodal.py`：多模态图片校验、Pillow 压缩、视觉模型转述与上下文注入，发送 `vision_start` / `vision_end` 事件。
- `ai_glossary.py`：AI 术语库（57 术语 / 8 分类）、搜索与解释渲染，供 `explain_ai_term` 工具与接口使用。
- `agent_tools.py`：本地工具注册与校验；含 `explain_ai_term`、`get_model_performance`、`get_model_benchmark`、`get_model_drift` 与 `search_knowledge_base`，共 15 个工具。
- `model_ops.py`：纯标准库的模型评测与治理模块：评测指标、Bootstrap 置信区间、Diebold-Mariano 检验、ECE 与可靠度、月度稳定性、数据指纹、模型版本注册表（Champion）与漂移监控。
- `requirements.txt`：可选 AI 依赖（langgraph / autogen-agentchat / autogen-ext / openai / tiktoken / langchain-core）；Pillow 为图片压缩可选依赖；核心分析仍零第三方依赖。
- `tests/`：标准库 `unittest` 单元测试，覆盖切分检索、索引持久化、文档管理、LangGraph 工作流、意图规划与质量自检、RAG 注入、AutoGen 审校、工具调用、提示词模板、LangChain 桥接、多模态、AI 术语库与 Web API。

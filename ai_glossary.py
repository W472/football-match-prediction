# -*- coding: utf-8 -*-
"""
=====================================================================
AI 名词解释 / 术语库
---------------------------------------------------------------------
面向简历展示与 Agent 工具调用的本地 AI 术语库（零依赖、可离线）：

  - 57 个 AI / 大模型 / RAG / Agent / LangChain / 多模态 / 评测术语；
  - 每个术语包含：中文名、英文名、别名、分类、简明定义、详细说明、
    「在本系统中的应用」以及相关术语；
  - 支持按分类浏览、关键词搜索（术语 / 别名 / 定义 / 系统应用）、
    精确或模糊解释；结构化 Markdown 由 prompt_templates 的
    glossary_explain 模板渲染；
  - 供 agent_tools 的第 15 个工具 explain_ai_term、GET /api/ai/glossary
    与前端「AI 能力栈 → AI 术语库」使用；知识库文档
    「08-AI名词解释与术语表.md」同步收录便于 RAG 检索。
=====================================================================
"""

import prompt_templates

CATEGORIES = [
    {"id": "prompt", "label": "提示词工程",
     "description": "系统提示词、模板、少样本与推理引导"},
    {"id": "llm", "label": "大模型基础",
     "description": "LLM、Token、Transformer、Embedding 等基础概念"},
    {"id": "rag", "label": "RAG 与检索",
     "description": "检索增强生成、切分、BM25、向量检索与引用"},
    {"id": "agent", "label": "Agent 与智能体",
     "description": "工具调用、ReAct、多智能体与工作流编排"},
    {"id": "langchain", "label": "LangChain 生态",
     "description": "LangChain、LCEL、Runnable、Retriever、LangGraph"},
    {"id": "multimodal", "label": "多模态",
     "description": "视觉语言模型、图像转述、OCR 与图片输入"},
    {"id": "tuning", "label": "训练与微调",
     "description": "微调、LoRA、RLHF 与量化"},
    {"id": "ops", "label": "评测与工程化",
     "description": "回测、显著性检验、漂移监控、护栏与可观测性"},
]
_CATEGORY_MAP = {c["id"]: c for c in CATEGORIES}


def _t(id, term, en, category, aliases, definition, detail, in_system, related):
    return {
        "id": id, "term": term, "en": en, "category": category,
        "aliases": list(aliases), "definition": definition, "detail": detail,
        "inSystem": in_system, "related": list(related),
    }


_TERMS = [
    # ------------------------- 提示词工程 -------------------------
    _t("prompt", "提示词", "Prompt", "prompt", ["Prompt"],
       "交给大模型的输入文本，用于说明任务、约束与期望输出格式。",
       "提示词质量直接影响输出稳定性；常见做法包括明确角色、给出约束、提供示例与规定输出格式。",
       "系统通过 prompt_templates.py 集中管理 10 个提示词模板，渲染后注入 Agent、审校与多模态流程。",
       ["prompt-engineering", "system-prompt", "prompt-template"]),
    _t("prompt-engineering", "提示词工程", "Prompt Engineering", "prompt", ["Prompt 工程"],
       "通过设计、测试与迭代提示词来稳定提升大模型任务表现的方法。",
       "包括角色设定、任务拆解、输出格式约束、少样本示例、分步推理与防注入等技巧。",
       "本系统用结构化系统提示词（四段式规则）+ 分析计划引导 + 审校提示 + 模板版本管理落地提示词工程。",
       ["prompt", "system-prompt", "prompt-template", "few-shot"]),
    _t("system-prompt", "系统提示词", "System Prompt", "prompt", ["System Message"],
       "在对话开始时注入、优先级最高的指令，用来设定模型角色与行为边界。",
       "系统提示词通常承载数据真实性红线、工具路由、口径与回答要求，不随每轮用户消息变化。",
       "llm_agent.py 的 DEFAULT_SYSTEM_PROMPT 即系统提示词，运行时追加当前时间、页面上下文、分析计划与 RAG 资料。",
       ["prompt", "prompt-template", "agent-orchestration"]),
    _t("prompt-template", "提示词模板", "Prompt Template", "prompt", ["模板提示词"],
       "带变量的可复用提示词文本，通过占位符渲染成具体指令。",
       "模板化便于版本管理、统一口径、接口预览与多场景复用。",
       "prompt_templates.py 定义模板 id / 版本 / 分类 / 变量，提供 render() 渲染、list_templates() 浏览与 /api/ai/prompts 接口。",
       ["prompt", "prompt-engineering", "langchain"]),
    _t("few-shot", "少样本提示", "Few-shot Prompting", "prompt", ["Few-shot", "少样本学习提示"],
       "在提示词中给出少量示例，让模型按示例格式和风格完成任务。",
       "通常 2~5 个高质量示例即可显著改善格式一致性与分类准确率，不需更新模型参数。",
       "本系统主要用规则约束 + 工具证据替代少样本示例，并在审校模板中给出明确输出要求。",
       ["prompt-engineering", "chain-of-thought", "fine-tuning"]),
    _t("chain-of-thought", "思维链", "Chain-of-Thought", "prompt", ["CoT", "思维链提示"],
       "引导模型分步推理的提示方法，让复杂任务先拆解中间步骤再给结论。",
       "可提升多步计算与推理质量，但会增加 Token 消耗；部分模型提供独立的推理内容字段。",
       "本系统的多步推理由 Agent 工具循环承担，并保留模型返回的 reasoning 字段用于调试。",
       ["few-shot", "react", "prompt-engineering"]),
    # ------------------------- 大模型基础 -------------------------
    _t("llm", "大语言模型", "Large Language Model", "llm", ["LLM", "大模型"],
       "基于海量文本训练、通过预测下一个 Token 生成文本的深度神经网络模型。",
       "具备理解、生成、工具调用等能力，但会产生幻觉且知识有截止时间，需要外部数据与检索补充。",
       "系统通过 OpenAI 兼容接口接入 DeepSeek / 通义千问 / OpenAI / Kimi / Ollama 等模型，配置存于 数据/大模型配置.json。",
       ["token", "transformer", "hallucination", "temperature"]),
    _t("token", "词元", "Token", "llm", ["Token", "令牌"],
       "大模型处理文本的基本单位，一个 Token 可能是一个字、词或词的一部分。",
       "计费、上下文长度与输出上限都以 Token 计量；中文通常约 1 字 ≈ 1 Token 左右。",
       "prompt_templates.estimate_tokens() 估算模板 Token；配置中的 max_tokens 限制单次回答长度。",
       ["llm", "context-window"]),
    _t("transformer", "Transformer 架构", "Transformer", "llm", ["Transformer"],
       "以自注意力机制为核心的序列建模架构，是现代大模型的基础结构。",
       "通过多头注意力并行建模长距离依赖，衍生出 GPT、BERT、T5 等模型家族。",
       "系统不训练大模型，只通过 API 调用；本地小模型（市场专家 / AI 融合层）为轻量校准与 MLP。",
       ["llm", "token", "embedding"]),
    _t("embedding", "向量表示", "Embedding", "llm", ["Embedding", "嵌入向量"],
       "把文本映射为稠密向量，使语义相近的文本在向量空间中距离更近。",
       "常用于语义检索、聚类与推荐；可由 Embedding 模型生成并存入向量数据库。",
       "本系统的 RAG 以 BM25F 词法检索为主，未依赖外部 Embedding 服务；术语表列出了接入方式。",
       ["rag", "vector-db", "semantic-search"]),
    _t("context-window", "上下文窗口", "Context Window", "llm", ["上下文长度"],
       "模型单次请求能接收的最大 Token 数量，包含输入提示与输出内容。",
       "窗口越大可放越多资料与历史对话，但成本和延迟也越高，需要控制注入的资料长度。",
       "系统限制历史消息最多 20 条、知识库上下文 3000 字、工具证据 7000 字以控制窗口占用。",
       ["token", "llm", "chunking"]),
    _t("hallucination", "幻觉", "Hallucination", "llm", ["模型幻觉", "编造"],
       "模型生成看似合理但与事实或输入资料不符的内容。",
       "常见于缺少依据的数据类问题，可通过检索增强、工具取证、约束提示与审校智能体降低。",
       "系统用数据真实性红线、本地工具取证、[来源: 标题] 引用、AutoGen 审校与质量自检多层抑制幻觉。",
       ["rag", "guardrails", "autogen"]),
    _t("temperature", "温度", "Temperature", "llm", ["采样温度"],
       "控制生成随机性的采样参数，值越低输出越稳定保守，越高越发散多样。",
       "事实问答与数据分析通常使用较低温度（0~0.4），创意写作可用更高温度。",
       "主模型默认温度 0.4，多模态转述与 AutoGen 审校固定 0.2，可在模型配置里调整。",
       ["llm", "token"]),
    # ------------------------- RAG 与检索 -------------------------
    _t("rag", "检索增强生成", "Retrieval-Augmented Generation", "rag", ["RAG", "检索增强"],
       "先从外部知识库检索相关资料，再把资料交给大模型生成回答的技术。",
       "由检索器与生成器组成，可提供可追溯引用、降低幻觉并让模型使用最新私有知识。",
       "knowledge_base.py 负责切分与 BM25F 检索，agent_graph 的 retrieve 节点检索 Top4 注入上下文并以 [来源: 标题] 引用。",
       ["retriever", "chunking", "bm25", "citation", "langchain"]),
    _t("retriever", "检索器", "Retriever", "rag", ["Retriever"],
       "根据查询从知识库找出相关文档片段的组件，是 RAG 的召回入口。",
       "常见实现包括 BM25 倒排检索、向量检索与混合检索，LangChain 中统一为 Retriever 接口。",
       "langchain_bridge.py 提供 FootballKBRetriever(BaseRetriever)，把本地 BM25F 接入 LangChain 生态。",
       ["rag", "bm25", "vector-db", "langchain"]),
    _t("chunking", "文档切分", "Chunking", "rag", ["切块", "分块"],
       "把长文档拆成大小合适、语义相对完整的片段，便于检索与注入。",
       "可按标题层级、段落或固定窗口切分并保留重叠；片段过大浪费上下文，过小丢失语义。",
       "knowledge_base.py 按 Markdown 标题层级分节、段落聚合与长段滑窗切块，保留标题与小节路径。",
       ["rag", "retriever", "context-window"]),
    _t("bm25", "BM25 检索", "BM25 / BM25F", "rag", ["BM25", "BM25F"],
       "基于词频、逆文档频率与文档长度归一化的经典词法相关性排序算法。",
       "BM25F 进一步支持字段加权（如标题、小节），对精确术语与数字检索效果稳定且可解释。",
       "本系统知识库以零依赖 BM25F 实现：倒排候选召回 + 标题 / 小节加权 + 短语与同义词加分。",
       ["rag", "retriever", "vector-db", "semantic-search"]),
    _t("vector-db", "向量数据库", "Vector Database", "rag", ["向量库", "Vector Store"],
       "存储向量并支持近似最近邻检索的数据库系统。",
       "常与 Embedding 模型配合实现语义检索，可选 FAISS、Milvus、Chroma 等。",
       "本系统为保持零外部依赖未引入向量数据库，使用本地倒排索引 + BM25F 作为轻量检索方案。",
       ["embedding", "semantic-search", "rag", "retriever"]),
    _t("semantic-search", "语义检索", "Semantic Search", "rag", ["语义搜索"],
       "基于语义相似度而非字面匹配的检索方式，通常使用向量表示计算相似度。",
       "能召回同义改写与不同表述的内容，但对专有名词与数字的精确匹配不如词法检索。",
       "本系统采用关键词 / 同义词扩展 + 短语加分的词法检索；术语表与知识库覆盖常见同义表述。",
       ["embedding", "vector-db", "bm25"]),
    _t("rerank", "重排", "Rerank", "rag", ["重排序", "Reranking"],
       "对初步召回的候选结果再次精排，提高相关性排序质量的步骤。",
       "常用交叉编码器或规则加权实现，是「召回-重排」两阶段检索的第二阶段。",
       "本系统 BM25F 打分内已叠加字段权重、覆盖率与短语加分，并在状态里展示 rerank 策略。",
       ["rag", "retriever", "bm25"]),
    _t("citation", "引用溯源", "Citation", "rag", ["引用", "来源标注"],
       "在回答中标注结论所依据的资料来源，方便核验与追溯。",
       "常见格式如 [来源: 文档标题] 或编号引用；能提升可信度并配合质量自检检查。",
       "系统要求知识类回答使用 [来源: 文档标题]，质量自检会检查缺失引用并给出提示。",
       ["rag", "guardrails", "hallucination"]),
    # ------------------------- Agent 与智能体 -------------------------
    _t("agent", "智能体", "Agent", "agent", ["Agent", "AI Agent"],
       "能自主规划步骤、调用工具、观察结果并迭代直至完成目标的模型系统。",
       "核心要素包括模型、规划、记忆与工具；与单轮问答的区别在于多步决策与外部行动。",
       "本系统 Agent 由 agent_graph.py 编排、llm_agent.run_agent 执行，最多 6 步多工具循环并输出 trace。",
       ["function-calling", "tool-use", "react", "agent-orchestration"]),
    _t("function-calling", "函数调用", "Function Calling", "agent", ["Tool Calling", "工具调用能力"],
       "模型按结构化格式返回要调用的函数名与参数，由外部程序执行后回填结果。",
       "通常与 JSON Schema 工具定义配合，支持多步循环与并行调用，是 Agent 的工具基础。",
       "agent_tools.py 提供 15 个本地工具的 JSON Schema，llm_agent 解析 tool_calls 并执行回填。",
       ["agent", "tool-use", "parallel-tool-calls"]),
    _t("tool-use", "工具使用", "Tool Use", "agent", ["工具调用"],
       "让模型借助外部函数、检索、计算或 API 获取信息并完成任务的机制。",
       "工具返回是实时数据的唯一来源，工具失败时应如实说明而不是凭空猜测。",
       "本系统 15 个本地工具覆盖比赛建模、球队、情报、榜单、模型评测与 AI 术语库等。",
       ["agent", "function-calling", "prompt"]),
    _t("react", "ReAct 范式", "ReAct", "agent", ["推理-行动循环"],
       "交替进行推理（Reasoning）与行动（Acting）的 Agent 范式，根据工具结果更新下一步。",
       "通过 Thought → Action → Observation 循环解决需要外部信息的多步问题。",
       "llm_agent.run_agent 的「模型思考 → 调工具 → 结果回填 → 再思考」循环即 ReAct 的工程实现。",
       ["agent", "tool-use", "chain-of-thought"]),
    _t("multi-agent", "多智能体", "Multi-Agent", "agent", ["多 Agent", "Multi-Agent System"],
       "由多个分工不同的智能体协作完成任务的系统架构。",
       "常见模式包括主从协作、审校 / 批评者、辩论与流水线，可提升复杂任务质量。",
       "本系统采用「主分析 Agent + AutoGen 审校智能体」双角色协作，审校失败自动回退草稿。",
       ["agent", "autogen", "agent-orchestration"]),
    _t("agent-orchestration", "Agent 编排", "Agent Orchestration", "agent", ["编排", "工作流编排"],
       "把规划、检索、工具调用、审校与质量检查组织成可控工作流的过程。",
       "编排层负责状态传递、事件流、错误兜底与引擎切换，让多阶段流程可观测、可回退。",
       "agent_graph.py 用 StateGraph 编排 plan→retrieve→agent[→review]，并输出 NDJSON 事件流与质量报告。",
       ["agent", "langgraph", "workflow-graph", "guardrails"]),
    _t("parallel-tool-calls", "并行工具调用", "Parallel Tool Calls", "agent", ["并行调用"],
       "模型在同一步返回多个独立工具调用时并发执行，减少总等待时间。",
       "需对相同工具与参数去重，并按模型返回顺序回填结果，保证消息顺序正确。",
       "llm_agent.run_agent 对同一步 tool_calls 去重后用线程池（最多 4 并发）并行执行。",
       ["function-calling", "tool-use", "agent"]),
    _t("workflow-graph", "工作流图", "Workflow Graph / StateGraph", "agent", ["StateGraph", "状态图"],
       "用节点表示处理步骤、边表示流转关系的图式工作流结构，可包含分支与条件循环。",
       "相比线性流程更易表达多阶段编排、状态共享与可恢复执行。",
       "agent_graph.py 定义 retrieve / agent / review 节点并通过 StateGraph 组装，兼容标准库顺序回退。",
       ["langgraph", "agent-orchestration", "agent"]),
    _t("autogen", "AutoGen", "AutoGen AgentChat", "agent", ["AutoGen AgentChat"],
       "微软开源的多智能体框架，可用 AgentChat 定义带系统提示的 AssistantAgent。",
       "适合构建审校、协作等独立智能体；依赖较重，可作为可选依赖按需加载。",
       "autogen_agents.py 用 AssistantAgent 做独立审校，结合计划、证据与知识库口径核对草稿并输出终稿。",
       ["multi-agent", "agent", "langgraph"]),
    # ------------------------- LangChain 生态 -------------------------
    _t("langchain", "LangChain", "LangChain", "langchain", ["LangChain 框架"],
       "面向大模型应用的开源开发框架，提供提示词、检索、链与服务集成抽象。",
       "核心包括 LCEL 表达式、Runnable 接口、Retriever、PromptTemplate 与输出解析器等组件。",
       "本系统安装 langchain-core 1.9.5，通过 langchain_bridge.py 在 RAG 检索与问答链路上真实使用。",
       ["langchain-core", "lcel", "runnable", "retriever"]),
    _t("langchain-core", "langchain-core", "langchain-core", "langchain", ["LangChain Core"],
       "LangChain 的核心抽象包，提供 Runnable、Prompt、Parser、Retriever 等基础组件。",
       "不依赖具体模型厂商 SDK，体积与依赖较小，便于在自有代码中直接组合 LCEL 管道。",
       "langchain_bridge.status() 探测并展示版本，缺失时自动降级到标准库实现且不影响主流程。",
       ["langchain", "lcel", "runnable"]),
    _t("lcel", "LangChain 表达式语言", "LCEL", "langchain", ["LangChain Expression Language", "LangChain 表达式"],
       "用管道符 | 把 Prompt、模型、解析器等组件组合成链的声明式语法。",
       "支持 invoke / stream / batch 等统一调用方式，并内置配置传递与回调能力。",
       "build_rag_qa_chain() 使用 ChatPromptTemplate | RunnableLambda | StrOutputParser 组成 LCEL 链。",
       ["langchain", "runnable", "chain", "langchain-core"]),
    _t("runnable", "Runnable", "Runnable", "langchain", ["Runnable 协议"],
       "LangChain 中所有可执行组件的统一接口，定义 invoke、batch、stream 等方法。",
       "RunnableLambda 可把任意 Python 函数包装成 Runnable，从而接入 LCEL 管道。",
       "langchain_bridge 用 RunnableLambda 包装知识库上下文构建与 LLM 调用，供 retrieve 节点和 rag_qa 链使用。",
       ["lcel", "langchain", "chain", "retriever"]),
    _t("chat-prompt-template", "聊天提示词模板", "ChatPromptTemplate", "langchain", ["ChatPromptTemplate"],
       "LangChain 中用于生成聊天消息列表（system / user / assistant）的提示词模板。",
       "支持从消息角色模板或字符串模板创建，输出 ChatPromptValue 可转成消息序列。",
       "langchain_bridge.build_rag_qa_chain() 用 ChatPromptTemplate.from_template 渲染 rag_qa 模板。",
       ["prompt-template", "langchain", "lcel"]),
    _t("output-parser", "输出解析器", "Output Parser", "langchain", ["OutputParser", "StrOutputParser"],
       "把模型输出解析成结构化或纯文本结果的组件。",
       "如 StrOutputParser 提取文本、JsonOutputParser 解析 JSON；可与 LCEL 链直接拼接。",
       "rag_qa LCEL 链末尾使用 StrOutputParser() 将模型输出规范化为纯文本。",
       ["lcel", "langchain", "runnable"]),
    _t("langgraph", "LangGraph", "LangGraph", "langchain", ["LangGraph StateGraph"],
       "LangChain 生态的图式工作流引擎，用状态节点与边编排有状态的智能体流程。",
       "支持条件分支、循环与可视化；适合需要多阶段协同与状态传递的 Agent 工作流。",
       "agent_graph.py 用 StateGraph 编排 retrieve→agent→review 节点，未安装时回退到标准库顺序流程。",
       ["langchain", "agent-orchestration", "workflow-graph"]),
    _t("chain", "链", "Chain", "langchain", ["Chain", "调用链"],
       "把多个步骤串联执行的流程封装，前一步输出作为后一步输入。",
       "LCEL 中用 | 组合 Runnable 即得到链；可分为顺序链、路由链、并行链等。",
       "本系统包含 rag_qa 检索问答链与 LangGraph 工作流两条链式实现，并在能力栈中展示。",
       ["lcel", "runnable", "langchain"]),
    # ------------------------- 多模态 -------------------------
    _t("multimodal", "多模态", "Multimodal", "multimodal", ["多模态理解", "Multimodal LLM"],
       "让模型同时理解和处理文本、图片、音频等多种模态信息的能力。",
       "常见用法是把图片转成 image_url 消息与文本一起输入，用于读图、识别与跨模态问答。",
       "multimodal.py 支持上传 4 张以内 PNG / JPEG / WEBP / GIF 图片，视觉转述后注入 Agent 对话。",
       ["vlm", "image-captioning", "data-url", "ocr"]),
    _t("vlm", "视觉语言模型", "Vision-Language Model", "multimodal", ["VLM", "多模态大模型"],
       "同时具备视觉编码与语言生成能力的模型，可看图回答文本问题。",
       "通过视觉编码器把图片转成向量，再与大模型语言部分联合推理；可配置独立视觉模型。",
       "模型配置新增 vision_model / vision_enabled：留空复用主模型，可单独指定支持图片的视觉模型。",
       ["multimodal", "image-captioning", "ocr"]),
    _t("image-captioning", "图像转述", "Image Captioning", "multimodal", ["图片描述", "识图转述"],
       "把图片内容转写成结构化文字描述的过程，便于后续文本流程使用。",
       "在 Agent 系统中常作为「视觉→文本」桥接步骤，让纯文本工具与模型理解图片线索。",
       "describe_image() 用 vision_caption 模板转述图片类型、球队、日期、比分与相关要点并注入用户消息。",
       ["multimodal", "vlm", "prompt-template"]),
    _t("ocr", "光学字符识别", "OCR", "multimodal", ["Optical Character Recognition", "文字识别"],
       "从图片中识别并按文本输出可见文字的技术。",
       "多模态模型可顺带完成截图内文字识别，而无需单独部署 OCR 引擎。",
       "视觉转述模板要求识别截图中的联赛、球队名、日期、比分与赔率文字，相当于内置 OCR 环节。",
       ["multimodal", "image-captioning", "vlm"]),
    _t("data-url", "Data URL", "Data URL (Base64)", "multimodal", ["Base64 图片", "data:image"],
       "把文件内容以 Base64 编码内嵌在 URL 中的数据格式，常用于前端传图。",
       "格式为 data:image/png;base64,...；需要限制大小并校验文件魔数防止伪造格式。",
       "上传图片须为 data URL；multimodal.parse_data_url() 校验魔数、4MB 上限，并在 Pillow 可用时压缩到 1280px。",
       ["multimodal", "vlm"]),
    # ------------------------- 训练与微调 -------------------------
    _t("fine-tuning", "微调", "Fine-tuning", "tuning", ["Fine-tune", "模型微调"],
       "在预训练模型基础上用领域数据继续训练，以适配特定任务或风格。",
       "可分为全参数微调与参数高效微调（如 LoRA），需要标注数据与训练资源。",
       "本系统不微调大模型，采用提示词工程 + RAG + 工具调用增强；本地 AI 融合层为自训练小网络。",
       ["lora", "rlhf", "few-shot"]),
    _t("lora", "LoRA", "Low-Rank Adaptation", "tuning", ["低秩适配"],
       "冻结原模型权重、只训练低秩增量矩阵的参数高效微调方法。",
       "大幅降低显存与存储开销，单卡即可微调数十亿参数模型，权重可插拔切换。",
       "本系统未使用 LoRA；术语表说明其原理与适用场景，模型能力通过提示词与检索增强实现。",
       ["fine-tuning", "quantization"]),
    _t("rlhf", "RLHF", "Reinforcement Learning from Human Feedback", "tuning", ["人类反馈强化学习"],
       "利用人类偏好数据训练奖励模型，再用强化学习优化大模型输出的对齐方法。",
       "可提升回答的有用性与安全性，流程包括监督微调、奖励建模与策略优化。",
       "本系统不进行 RLHF 训练；通过系统提示词红线、质量自检与审校智能体实现轻量行为约束。",
       ["fine-tuning", "guardrails"]),
    _t("quantization", "量化", "Quantization", "tuning", ["模型量化"],
       "用更低精度（如 INT8 / INT4）表示模型权重与计算，降低显存占用并加速推理。",
       "常见方法有 GPTQ、AWQ、GGUF 量化等，适合本地部署与消费级显卡。",
       "本系统本地部署时可通过 Ollama 使用量化后的开源模型（如 qwen2.5:7b）。",
       ["fine-tuning", "lora", "llm"]),
    # ------------------------- 评测与工程化 -------------------------
    _t("overfitting", "过拟合", "Overfitting", "ops", ["过度拟合"],
       "模型过度记忆训练样本细节，在训练集表现好但泛化到新数据变差的现象。",
       "可通过正则化、交叉验证、时间前向验证与更早停止来缓解。",
       "足球模型使用时间衰减加权、岭正则与时间前向回测验证，避免使用未来信息与过拟合。",
       ["backtest", "uncertainty"]),
    _t("backtest", "时间前向回测", "Walk-forward Backtest", "ops", ["回测", "滚动回测"],
       "按时间顺序滚动拟合与预测，只用历史数据预测未来比赛来评估模型表现。",
       "比随机切分更接近实盘；常用命中率、对数损失、Brier 分数与校准误差衡量。",
       "model_ops.py 与「模型评测」页实现时间前向滚动回测，Agent 可通过 get_model_performance 查询结果。",
       ["bootstrap", "diebold-mariano", "ece", "overfitting"]),
    _t("confidence-interval", "置信区间", "Confidence Interval", "ops", ["可信区间", "CI"],
       "由样本估计出的参数或指标区间，表示一定置信水平下真实值可能落在此范围。",
       "区间越窄说明估计越稳定；若区间跨过基准值，则不能宣称显著优于基准。",
       "评测中心对对数损失、命中率等指标给出 Bootstrap 95% 置信区间，并在预测结果给出 90% 参数区间。",
       ["bootstrap", "uncertainty", "diebold-mariano"]),
    _t("bootstrap", "Bootstrap 重采样", "Bootstrap Resampling", "ops", ["自助法", "Bootstrap"],
       "对样本有放回重复抽样并重复计算统计量，从而估计分布与置信区间的方法。",
       "不依赖分布假设，适合对数损失、命中率等指标的区间估计；固定随机种子可复现。",
       "model_ops.bootstrap_ci() 默认重采样 240 次（固定种子），为回测指标给出 95% 区间。",
       ["confidence-interval", "uncertainty", "backtest"]),
    _t("diebold-mariano", "Diebold-Mariano 检验", "Diebold-Mariano Test", "ops", ["DM 检验", "DM检验"],
       "比较两个预测模型损失差异是否统计显著的假设检验方法。",
       "对逐场损失差做检验，常用 Newey-West 方差处理序列相关；p<0.05 且样本充足才判显著。",
       "评测中心计算 DM 统计量与双侧 p 值，判定模型相对固定基准显著更优 / 更差 / 无显著差异。",
       ["backtest", "confidence-interval", "bootstrap"]),
    _t("ece", "期望校准误差", "Expected Calibration Error", "ops", ["ECE", "校准误差"],
       "衡量预测概率与实际命中频率偏差的指标，越小说明概率越可信。",
       "按置信度分桶后比较平均预测概率与实际命中率，以样本占比加权求平均绝对偏差。",
       "评测中心输出 ece1x2 与可靠度表，漂移监控对校准偏差超过阈值的模型给出告警。",
       ["backtest", "uncertainty", "diebold-mariano"]),
    _t("data-drift", "数据漂移", "Data Drift", "ops", ["漂移", "概念漂移"],
       "线上数据的分布或特征关系随时间变化，导致模型效果下降的现象。",
       "监控维度包括数据时效、分布偏移、性能漂移与校准漂移，严重时提示补数据或重训。",
       "model_ops 漂移监控工具 get_model_drift 与「模型评测」页展示健康状态与告警，只提示不自动改模型。",
       ["backtest", "ece", "uncertainty"]),
    _t("uncertainty", "不确定性量化", "Uncertainty Quantification", "ops", ["UQ", "不确定性"],
       "量化模型预测中由参数估计误差等来源导致的不确定范围。",
       "可用 Laplace 近似、Bootstrap 或蒙特卡洛采样传播误差，给出预测区间与标准误。",
       "analyze_match 返回 uncertainty（90% 预测区间），模型卡展示 Laplace 对角 Fisher 参数标准误。",
       ["confidence-interval", "bootstrap", "backtest"]),
    _t("guardrails", "护栏", "Guardrails", "ops", ["安全护栏", "质量护栏"],
       "对模型输入输出进行约束、校验与拦截的机制，防止越界或错误内容。",
       "包括系统提示词约束、工具证据校验、输出格式检查、质量评分与人工确认等。",
       "系统用数据真实性红线、引用与风险提示检查、AutoGen 审校与 _quality_check 评分构成多层护栏。",
       ["hallucination", "citation", "observability"]),
    _t("observability", "可观测性", "Observability", "ops", ["可观测"],
       "通过日志、指标、链路追踪等手段观察系统内部运行状态的能力。",
       "对 AI 应用而言包括提示词版本、工具调用 trace、Token 用量、延迟与质量评分记录。",
       "每次对话产出 NDJSON 事件流、工具 trace、Token 用量、质量评分与完成度，并持久化到浏览器历史。",
       ["guardrails", "agent-orchestration", "token"]),
]
_TERM_MAP = {t["id"]: t for t in _TERMS}
_ALIAS_INDEX = {}
for _tpl in _TERMS:
    for _key in [_tpl["id"], _tpl["en"], _tpl["term"]] + _tpl["aliases"]:
        _ALIAS_INDEX.setdefault(str(_key).strip().lower(), _tpl["id"])


# ---------------------------------------------------------------------
# 查询 / 搜索
# ---------------------------------------------------------------------
def _public(term):
    cat = _CATEGORY_MAP.get(term["category"], {})
    out = dict(term)
    out["aliases"] = list(term["aliases"])
    out["related"] = list(term["related"])
    out["categoryLabel"] = cat.get("label", term["category"])
    return out


def list_categories():
    """分类列表（含每个分类的术语数）。"""
    counts = {}
    for t in _TERMS:
        counts[t["category"]] = counts.get(t["category"], 0) + 1
    return [dict(c, count=counts.get(c["id"], 0)) for c in CATEGORIES]


def get_term(key):
    """按 id / 中文名 / 英文名 / 别名精确定位术语；找不到返回 None。"""
    k = str(key or "").strip().lower()
    if not k:
        return None
    tid = _ALIAS_INDEX.get(k)
    if tid and tid in _TERM_MAP:
        return _public(_TERM_MAP[tid])
    return None


def _score(term, q):
    ql = q.lower()
    keys = [term["id"], term["term"], term["en"]] + term["aliases"]
    keys_l = [str(x).lower() for x in keys]
    if ql in keys_l:
        return 100
    if any(k.startswith(ql) for k in keys_l):
        return 70
    if any(ql in k for k in keys_l):
        return 50
    if ql in term["definition"].lower():
        return 25
    hay = " ".join([term["detail"], term["inSystem"],
                    " ".join(term["related"]), term["category"]]).lower()
    if ql in hay:
        return 12
    return 0


def search_terms(q="", category="", limit=200):
    """按关键词与分类搜索术语，相关度从高到低排序（无关键词时按分类顺序列出全部）。"""
    query = str(q or "").strip()
    cat = str(category or "").strip().lower()
    rows = []
    for idx, t in enumerate(_TERMS):
        if cat and cat != "all" and t["category"] != cat:
            continue
        if query:
            sc = _score(t, query)
            if sc <= 0:
                continue
            rows.append((sc, idx, t))
        else:
            rows.append((0, idx, t))
    rows.sort(key=lambda x: (-x[0], x[1]))
    try:
        n = max(1, min(200, int(limit)))
    except (TypeError, ValueError):
        n = 200
    return [_public(t) for _, _, t in rows[:n]]


def _related_names(ids):
    names = []
    for rid in ids or []:
        t = _TERM_MAP.get(rid)
        names.append("%s（%s）" % (t["term"], t["en"]) if t else str(rid))
    return names


def format_term(term):
    """用 prompt_templates 的 glossary_explain 模板渲染 Markdown 解释。"""
    if not isinstance(term, dict):
        term = get_term(term)
    if not term:
        raise ValueError("未找到 AI 术语")
    cat = _CATEGORY_MAP.get(term.get("category"), {})
    return prompt_templates.render("glossary_explain", {
        "term": term.get("term") or "",
        "en": term.get("en") or "",
        "category": cat.get("label") or term.get("categoryLabel") or term.get("category") or "",
        "definition": term.get("definition") or "",
        "detail": term.get("detail") or "",
        "in_system": term.get("inSystem") or "",
        "related": "、".join(_related_names(term.get("related"))) or "无",
    })


def _clean_query(q):
    """去掉常见疑问前后缀，便于把「什么是多模态？」这类问法归一到术语名。"""
    s = str(q or "").strip()
    for pre in ("请解释一下", "请介绍一下", "解释一下", "介绍一下", "什么是",
                "什么叫", "啥是", "请问", "解释", "介绍"):
        if s.startswith(pre) and len(s) > len(pre):
            s = s[len(pre):]
            break
    for suf in ("是什么意思", "什么意思", "是什么", "的含义", "的定义", "的概念",
                "怎么理解", "怎么用", "？", "?", "。", ".", "！", "!"):
        if s.endswith(suf) and len(s) > len(suf):
            s = s[:-len(suf)].strip()
    return s.strip(" ，,。？?!！：:")


def explain_term(key):
    """精确或模糊解释一个术语：返回 {found, term, markdown, related, query}。

    找不到时抛 ValueError（带可操作提示，HTTP 层按 400 返回）。
    """
    q = str(key or "").strip()
    if not q:
        raise ValueError("缺少要解释的 AI 术语（term）")
    term = get_term(q)
    matched_by = "exact"
    if term is None:
        hits = search_terms(q, limit=1)
        if hits:
            term = hits[0]
            matched_by = "search"
    if term is None:
        cleaned = _clean_query(q)
        if cleaned and cleaned != q:
            term = get_term(cleaned)
            if term is None:
                hits2 = search_terms(cleaned, limit=1)
                if hits2:
                    term = hits2[0]
            if term is not None:
                matched_by = "search"
    if term is None:
        raise ValueError("术语库里没有找到「%s」，可以试试 explain_ai_term 的常见词，"
                         "例如 提示词、RAG、Agent、多模态、LangChain、Embedding、LCEL、"
                         "Function Calling、Bootstrap 等" % q[:40])
    related = []
    for rid in term.get("related") or []:
        rt = _TERM_MAP.get(rid)
        if rt:
            related.append({"id": rt["id"], "term": rt["term"], "en": rt["en"]})
    return {
        "found": True,
        "query": q,
        "matchedBy": matched_by,
        "term": term,
        "markdown": format_term(term),
        "related": related,
    }


def stats():
    """术语库概览。"""
    return {
        "total": len(_TERMS),
        "categories": list_categories(),
        "chars": sum(len(t["definition"]) + len(t["detail"]) + len(t["inSystem"])
                     for t in _TERMS),
    }


if __name__ == "__main__":
    import json
    print(json.dumps(stats(), ensure_ascii=False, indent=2))
    print(explain_term("RAG")["markdown"])

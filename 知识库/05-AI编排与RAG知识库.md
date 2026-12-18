# AI 编排与 RAG 知识库

本文说明系统 AI 助手的新版工程化架构：LangGraph 工作流、AutoGen 审校、RAG 知识库检索与引用规则。

## 编排架构

- 对话入口 `POST /api/ai/chat` 由 `agent_graph.py` 统一编排；支持三种引擎（可在「模型配置」里选择）：
  - **LangGraph（默认自动）**：用 `StateGraph` 编排工作流节点 `retrieve`（RAG 检索）→ `agent`（多步工具调用循环）→ 结束；如配置为 AutoGen 模式还会经过 `review` 节点。
  - **LangGraph + AutoGen 审校**：在 LangGraph 工作流末尾增加一个基于 AutoGen AgentChat `AssistantAgent` 的独立审校智能体，核对草稿与证据并输出修订后的最终回答。
  - **经典循环**：不依赖 LangGraph 的标准库顺序流程（仍可启用 RAG 检索），用于环境未安装可选依赖时的兜底。
- 当环境没有安装 `langgraph` / `autogen-agentchat` 时，系统会自动回退到标准库实现，核心模型、数据和页面仍可正常使用；安装可选依赖后自动解锁完整工作流。
- 流式事件在原有 `llm_start` / `tool_start` / `tool_end` / `final` / `error` 基础上新增 `workflow_start`、`rag_start`、`rag_end`、`review_start`、`review_end`，前端实时展示编排阶段与知识库命中。

## RAG 与知识库

- 知识库来源包括 `知识库/` 目录下的 Markdown / TXT 文档（可在页面新增、编辑、删除）以及只读的项目 `README.md`。
- 文档按 Markdown 标题层级分节、段落聚合与长段滑窗切块；索引持久化到 `数据/RAG索引.json`，文档变化时自动检测并重建。
- 检索采用 BM25（中文双字切分 + 英文/数字词），带标题 / 小节加权、短语命中加成与领域同义词扩展；返回命中片段、来源标题、小节与分数。
- 对话时编排器先检索 Top K 知识片段注入系统提示，模型回答方法论、口径、使用说明类问题时应优先依据知识片段，并用 `[来源: 标题]` 标注引用；涉及实时数据（比分、概率、积分榜、情报）仍必须以本地工具返回为准。
- Agent 还注册了 `search_knowledge_base` 工具，模型可在需要时主动深入检索知识库；当前共 11 个本地工具。
- 知识库接口：`GET /api/kb/status`、`GET /api/kb/docs`、`GET /api/kb/doc?id=`、`GET /api/kb/search?q=&k=`、`POST /api/kb/add`、`POST /api/kb/delete`、`POST /api/kb/rebuild`。

## 工程化目录与测试

- `knowledge_base.py`：知识库切分、BM25 检索、上下文拼装、文档 CRUD 与索引持久化（零依赖）。
- `agent_graph.py`：LangGraph 工作流与标准库回退流程、RAG 注入、事件流。
- `autogen_agents.py`：AutoGen 审校适配器（独立智能体模型客户端、超时与失败回退）。
- `agent_tools.py`：本地工具注册与校验；新增 `search_knowledge_base`。
- `requirements.txt`：可选 AI 编排依赖（langgraph / autogen-agentchat / autogen-ext / openai / tiktoken）；核心分析仍零第三方依赖。
- `tests/`：标准库 `unittest` 单元测试，覆盖切分检索、索引持久化、文档管理、LangGraph 工作流、RAG 注入、AutoGen 审校与工具调用。

晓寒AI回复系统 · 微信小程序版（员工移动端）v1.1.1
================================================

【定位】员工在微信里登录接单、处理智能体生成结果；管理员可看数据、管员工、切换生成智能体与自动外发开关。深空指挥舱风格，全面屏适配。

【v1.1.1 新增：待粘贴与智能体自动外发】
- 智能体角色：智能体负责调用生成结果。自动外发关闭时，员工复制结果粘贴到对应店铺；自动外发开启时，系统自动发送到对应店铺，并在待粘贴页显示已外发记录。
- 新增「待粘贴」页：工作台入口带待处理角标；列表显示店铺、平台、客户问题与智能体结果，可点开看全文、一键复制结果、标记已粘贴或忽略；筛选包含待粘贴、已外发、已粘贴、已忽略。
- 会话页生成结果后可选择店铺并存入待粘贴，也可直接复制结果。当前店铺开启自动外发时，智能体结果生成后自动外发；关闭时走复制粘贴流程。
- 「Agent智能体」页新增「智能体自动外发」开关状态：按店铺显示，默认关闭，管理员可切换（POST /api/mp/agents/autosend）；员工仅可查看。切换当前生成智能体与“智能体优先生成”开关保留。
- 后端需 v1.5.1（待粘贴与自动外发接口）；旧后端连接时页面友好降级提示「需后端 v1.5.1」，生成结果可存本机待粘贴并复制使用，其余功能不受影响。

【v1.1 Agent智能体】
- 「我的」页（管理员）新增「Agent智能体」入口：查看当前生成大脑、智能体优先生成开关、智能体自动外发开关、可用智能体列表与连接状态，管理员可切换当前生成智能体、开关优先生成模式与按店铺自动外发，每个智能体可一键测试连接。
- 可接入：OpenClaw、WorkBuddy、Codex、豆包、谷歌Gemini、Hermes Agent、通用Webhook，以及 DeepSeek/GPT/Kimi/通义千问/智谱GLM/文心一言/腾讯混元/MiniMax/本地Ollama 等大模型。接口地址与 Key 在电脑后台「Agent智能体」页配置，小程序做状态查看与切换。
- 工作台新增「当前生成大脑」小卡与「待粘贴」入口（管理员点开可管理，员工可处理待粘贴）。
- 生成结果与 AI 气泡标注来源（智能体名 / 本地知识库检索 / FAQ 直答等）。
- 后端需 v1.5.1（智能体状态、待粘贴与自动外发接口）；旧后端连接时页面友好降级提示，其余功能不受影响。

【功能清单】
1. 登录页：填服务器地址（部署后的 https 域名）+ 账号密码登录（管理员/员工同一入口）；首次登录强制改密；另有「演示模式」无服务器可先看全流程（模拟数据）。
2. 工作台：今日会话/自动回复率/待人工/我接待中数据卡、当前生成大脑小卡、待粘贴入口与角标、待人工提醒、快捷入口、公司切换（队列与会话按公司过滤）、近 7 日趋势条。30 秒自动刷新，待人工数同步到 tab 角标，待粘贴数同步到工作台角标。
3. 待人工队列：公司/平台/问题/等待时长（≥10 分钟红框提醒），全部/未接单/我的筛选，一键接单。
4. 待粘贴：店铺/平台/客户问题/智能体结果列表，点开看全文，一键复制结果，标记已粘贴或忽略；已外发记录单独筛选查看。
5. 会话回复：客户/AI/客服完整上下文（AI 气泡标注来源）；生成结果可选择店铺存入待粘贴或复制；当前店铺开启自动外发时智能体结果自动发送，关闭时走复制粘贴流程；人工发送 / 人工发送并结单 / 结单保留。
6. 会话列表：全部客户会话聚合，待人工红标，点开看上下文。
7. 数据看板：今日/7日/30日切换，指标卡、自动回复率环形图（canvas）、趋势条、公司排行、平台与漏斗、员工效能。
8. 我的：在线状态（在线/忙碌/离线，影响自动分配）、待粘贴入口、服务器地址修改、改密码、退出登录；管理员多出员工管理（新增/启停/重置密码/删除，上限 10 人，公司分配细项在电脑后台调）与 Agent智能体（见上）。

【合规说明（按既定规则）】本小程序不含 PK 邀约/邀请码、不含一键分享链接功能，仅微信原生转发，避免违规风险。

【后端接口契约（v1.5.1 智能体、待粘贴与自动外发接口，小程序已按此对接）】
- GET /api/mp/agents → {ok, server_version, current_agent, brain_mode, brain_label, autosend, autosend_by_company:{company_id:bool}, companies:[{id,name,autosend}], agents:[{id,name,kind(agent/model),desc,model,configured,connected,latency_ms,error}]}
- POST /api/mp/agents/select {agent_id}（管理员）→ {ok, current_agent, brain_label}
- POST /api/mp/agents/brain {enabled}（管理员）→ {ok, brain_mode, brain_label}
- POST /api/mp/agents/autosend {enabled, company_id?}（管理员；按店铺开关，默认关闭；无 company_id 时为全局开关）→ {ok, autosend, autosend_by_company, companies}
- POST /api/mp/agents/test {agent_id} → {ok, connected, latency_ms, error}
- GET /api/mp/home 可选带 brain:{agent_id,agent_name,brain_mode,label} 与 paste_pending/paste_count、autosend/autosend_by_company；不带时小程序自动调智能体与待粘贴接口补齐。
- GET /api/mp/paste → {ok, paste_pending, paste_sent, items:[{id,company_id,shop_name/company_name,platform/channel,question,result,agent_name,source_label,status(pending/sent/done/ignored),auto_sent,sent_at,created_at}]}
- POST /api/mp/paste {company_id,shop_name,platform,question,result,source_kind,source_label,auto_send,session_id,handoff_id} → {ok,item}；当前店铺自动外发开启且结果来自智能体时 item.status=sent。
- POST /api/mp/paste/{id}/done → {ok,item}；POST /api/mp/paste/{id}/ignore → {ok,item}
- POST /api/mp/suggest 返回可选带 source_label / agent / agent_name / auto_sent / paste_status，用于结果来源与自动外发状态标注；messages 中 AI 条目可选带 mode/agent/agent_name/source_label。
旧后端无上述接口（404）时小程序降级提示「需后端 v1.5.1」；待粘贴结果存本机并可复制，不影响接单与人工回复。

【后端接口增补（v1.4.1，向后兼容）】
新增 /api/mp/* 小程序专用接口：30 天 token 登录、工作台摘要、待人工队列（含等待分钟）、会话详情上下文、接单、回复（多轮留痕+连接器发回）、结单、AI 话术生成（不落日志）、会话聚合列表、看板精简版、公司切换、员工列表（管理员）、在线状态、改密码。旧 /api/auth 与 /api/admin 接口不变。接口文档见仓库 docs/接口文档.md v1.4.1 节，gh-pack 已同步。

【使用步骤】
1. 先把后端部署到公网（Render/Oracle/国内轻量服务器），拿到 https 域名。
2. 微信开发者工具导入本工程（project.config.json 的 appid 改成你的小程序 AppID；当前为 touristappid 游客模式，仅供预览）。
3. 小程序后台「开发管理 → 开发设置 → 服务器域名」把你的域名加入 request 合法域名（须 https、已备案）。
4. 体验版扫码测试：登录页填服务器地址 → 用管理员/员工账号登录 → 接单回复全流程。
5. 提交审核发布：类目选「工具-效率」或与营业执照匹配的类目；客服类功能如实填写服务内容。

【用户侧发布前置（需你本人完成）】
- 注册微信小程序账号（个人/企业主体；企业主体可开通更多类目与支付等能力）。
- 服务器域名 ICP 备案 + HTTPS 证书（国内服务器必需；海外服务器免备案但访问慢且仍需 https）。
- 小程序后台配置 request 合法域名；如需订阅消息提醒新转人工，另行申请订阅消息模板（本版未接，队列靠打开小程序刷新/30 秒轮询）。
- 审核材料：小程序名称、图标（已备 images/logo.png）、简介、服务类目、隐私政策（收集账号信息用于员工登录，需在后台填隐私指引）。

【测试说明】已做三遍桩测（Node 逻辑层：管理员全流程/员工权限拦截/旧后端降级，68 项断言全过，覆盖待粘贴列表/复制/标记/忽略、已外发筛选、自动外发开关按店铺生效、生成后自动发送与关闭时粘贴流程）+ 模拟测试页（桌面→微信→小程序列表→进入，接单/生成结果/存入待粘贴/复制标记/自动外发开关/已外发记录/返回保状态均实测）。模拟 ≠ 微信开发者工具编译，真机与审核以开发者工具为准。主包约 100KB，远低于 2MB 上限。

【初始账号】管理员 admin / xiaohan2026（首次登录强制改密）；员工账号在电脑后台或小程序「员工管理」创建。

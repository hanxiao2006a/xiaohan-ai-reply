# 晓寒AI回复系统

综合智能 AI 客服回复系统（v1.5.1）：大模型自动回复（DeepSeek/Kimi/通义/智谱/豆包/文心/混元/MiniMax/GPT/本地模型）+ Agent智能体生成（OpenClaw/WorkBuddy/Codex/豆包/Gemini/Hermes/Webhook；默认待粘贴，公司开启自动外发后经连接器发送并留记录）+ 多公司知识库（100 公司 × 树形文件夹）+ 晓寒词典中英切换 + 微信客服连接器 + MCP/REST 智能体接口 + 5 个动态数据看板 + 一键导出 + 员工权限（1 管理员 + 10 员工）。

## 在线预览
GitHub Pages 托管的是交互预览版（演示数据）：打开仓库 Pages 地址即可体验界面与风格实验室。

## 运行正式版
- 本地：`python3 app.py` 后打开 http://127.0.0.1:8765/（初始 admin / xiaohan2026，首次强制改密）
- Docker：`docker build -t xiaohan-ai-reply . && docker run -p 8765:8765 -e HOST=0.0.0.0 xiaohan-ai-reply`
- 云端免费部署：Render（render.yaml 蓝图）/ Hugging Face Spaces（Docker）/ Oracle Always Free（oracle/install.sh），详见部署说明。

## 说明
GitHub Pages 只能托管静态页面，正式版后端需部署到上述云平台或本地运行。

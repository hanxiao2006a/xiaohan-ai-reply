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

## HTML 全功能版（v1.0.4）

v1.0.4 大模型与 Agent智能体为两个独立板块（大模型：DeepSeek/GPT 等；Agent智能体：OpenClaw/WorkBuddy/Codex/豆包/谷歌Gemini/Hermes/Webhook），回复大脑二选一。v1.0.4 智能体负责调用生成、结果进待粘贴复制到对应店铺，含按店铺的自动外发开关（默认关）。

- 文件：`晓寒AI回复系统-HTML全功能版.html`（使用说明：`晓寒AI回复系统-HTML全功能版-使用说明.txt`）
- 直达链接：https://hanxiao2006a.github.io/xiaohan-ai-reply/%E6%99%93%E5%AF%92AI%E5%9B%9E%E5%A4%8D%E7%B3%BB%E7%BB%9F-HTML%E5%85%A8%E5%8A%9F%E8%83%BD%E7%89%88.html

## 微信小程序版（v1.1.1）

v1.1.1 新增「待粘贴」页（一键复制/标记已粘贴/忽略）与智能体自动外发开关（按店铺，默认关，管理员可切换），话术可存入待粘贴并查看已外发记录；需后端 v1.5.1，旧后端降级。

- 文件：`miniprogram/晓寒AI回复系统-微信小程序版.zip`（说明：`miniprogram/README.md`）

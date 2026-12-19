# 晓寒AI回复系统

综合智能 AI 客服回复系统：多模型网关（DeepSeek/Kimi/通义/智谱/豆包/文心/混元/MiniMax/GPT/本地模型）+ 多公司知识库（100 公司 × 树形文件夹）+ 晓寒词典中英切换 + 微信客服连接器 + MCP/REST 智能体接口 + 5 个动态数据看板 + 一键导出 + 员工权限（1 管理员 + 10 员工）。

## 在线预览
GitHub Pages 托管的是交互预览版（演示数据）：打开仓库 Pages 地址即可体验界面与风格实验室。

## 运行正式版
- 本地：`python3 app.py` 后打开 http://127.0.0.1:8765/（初始 admin / xiaohan2026，首次强制改密）
- Docker：`docker build -t xiaohan-ai-reply . && docker run -p 8765:8765 -e HOST=0.0.0.0 xiaohan-ai-reply`
- 云端免费部署：Render（render.yaml 蓝图）/ Hugging Face Spaces（Docker）/ Oracle Always Free（oracle/install.sh），详见部署说明。

## 说明
GitHub Pages 只能托管静态页面，正式版后端需部署到上述云平台或本地运行。


## 微信小程序版（v1.4.1）

员工移动端：登录、工作台、待人工队列、接单回复、AI 话术、看板、员工管理，后端接口为 app.py 新增的 `/api/mp/*` 小程序接口。

- 工程位置：`miniprogram/`（工程包 `miniprogram/晓寒AI回复系统-微信小程序版.zip`，说明见 `miniprogram/README.md`）
- 合规说明：不含 PK 邀约与一键分享链接。
- 发布要求：需小程序 AppID + 后端 https 域名（国内 ICP 备案）+ request 合法域名配置。

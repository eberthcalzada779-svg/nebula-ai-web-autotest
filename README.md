# 智测星云 — 基于 AI 辅助生成的 Web 端自动化测试平台

> **毕业设计开源项目（V3.7）**｜融合 **大模型（LLM）+ 实时精简 DOM 感知 + 自定义定位元素库 + Playwright 自动化执行 + 定位失败自愈 + 五维智能归因 + Allure 双版本报告 + 可审计反馈包** 的全栈 Web UI 自动化测试工程平台。
>
> ⚠️ **非商业开源声明**：本项目遵循 **PolyForm Noncommercial License 1.0.0**（详见 [LICENSE](./LICENSE)），欢迎学习、研究与交流，**严禁任何个人或机构用于任何商业或盈利行为**。

---

## 一、项目核心痛点与设计理念

传统 Web UI 自动化测试（如手写 Selenium / Playwright + 脆弱 XPath）长期面临三大难题：
1. **脚本编写门槛高、耗时久**：面对上百条自然语言测试用例，人工编写与维护脚本成本极高；
2. **前端改版即大面积失效**：按钮属性或 DOM 层级微调就会导致测试雪崩；
3. **失败排错难、数据难审计**：环境拦截、登录态过期、定位失效与站点真实 Bug 混为一谈，报告难以直接交付复核。

**智测星云**通过一套端到端工程闭环给出了落地解法：

```mermaid
flowchart LR
    A["导入定位元素库 + 自然语言用例<br/>(原始文档 100% 只读保护)"] --> B["前置会话与门禁预检<br/>(Cookie 过期预警 + 多页采样)"]
    B --> C["阶段 1：限流并发批量预生成<br/>(按页精准匹配定位库 + 实时精简 DOM + AST 安全守卫)"]
    C --> D["阶段 2：Playwright 真机执行<br/>(看门狗防孤儿进程 + 匿名/退出隔离 + 定位失败自愈)"]
    D --> E["五维智能归因与修订建议<br/>(不洗白真实站点缺陷)"]
    D --> F["在线/离线单文件 Allure + 零依赖 .py + 三方对账 ZIP"]
```

---

## 二、核心功能亮点

- **全栈严肃工程风界面**：Vue 3 + Vite + Element Plus + ECharts，支持**浅色 / 深色 / 跟随系统**三态切换，单进程打包托管一键启动。
- **原始文档 100% 只读保护**：支持 Excel / CSV / JSON / YAML 导入测试用例与自定义定位元素库，SHA-256 校验去重，绝不修改用户原文件；自动按目标页面相关度打分匹配大型定位库（杜绝截断丢失）。
- **实时 DOM 精简与多模型兼容**：Playwright 自动提取目标页核心交互节点（实测 DOM 压缩率 **80% ~ 94%**），通过 OpenAI 兼容协议支持 **DeepSeek / 通义千问 / 智谱 / 本地 Ollama**，并提供内置离线演示模式。
- **AST 白名单 + Playwright API 静态 Lint 守卫**：拦截危险模块调用、已废弃/错误 API（`wait_for_response`、`expect_navigation`、`expect(response)`）及恒真弱断言（防止假通过），检出即自动反馈大模型重试修复。
- **两阶段高速批跑与实时总进度看板**：支持限流 3 并发批量预生成全部脚本再串行执行；执行中心顶部实时展示阶段进度、通过/自愈/失败计数、预计剩余时间（ETA）且 `running` 永远置顶。
- **高可靠看门狗与智能定位自愈**：Playwright 软超时 + 子进程硬超时熔断 + Windows `taskkill /F /T` 整棵进程树清剿防孤儿 Chromium；对前端改版与 `strict mode` / `hidden` / 样式层遮挡触发最小化自愈，同时严格保护业务断言绝不洗白真实 `site_bug`。
- **可审计交付产物**：支持在线多文件 Allure、断网可双击打开的单文件离线 HTML、零平台依赖独立可运行 `.py` 脚本，以及自带 `00_索引.md`（三方对账表）与 `reproduce.md` 的自定义 7 类反馈包 ZIP。
- **内置可复现实验靶场（「星云演示商城」）**：支持 V1 / V2 前端改版一键切换、3 个可控缺陷注入开关与沙盒数据一键重置，直接用于论文对比实验与现场答辩演示。

---

## 三、技术栈

| 层级 | 核心技术 |
| :--- | :--- |
| **前端** | Vue 3.5、Vite 6、Element Plus 2.8、Vue Router 4、Axios、ECharts 5 |
| **后端** | Python 3.13、FastAPI、Uvicorn、SQLAlchemy 2.0、SQLite (WAL)、PyJWT |
| **自动化与报告** | Playwright (sync_api)、pytest、allure-pytest、Allure CLI 2.x |
| **大模型与解析** | OpenAI 兼容 SDK、httpx、openpyxl、pandas、PyYAML |

---

## 四、真实工程验证基线

- **平台自动化回归**：19 项后端核心/加固单元测试 + Playwright 真机全生命周期 E2E（星云演示商城 V1 通过 → V2 自愈通过 → 缺陷注入精准识别 `site_bug`）+ 前端生产构建全部通过。
- **真实开源电商（ShopXO）120 条用例 + 139 条定位元素端到端实测**：完整跑通 120 条脚本并发预生成、120 条真机执行（0 取消）、在线/离线 Allure 总报告、114 个 AST 校验通过的独立 `.py` 脚本及三方对账 0 冲突可审计反馈包。

---

## 五、快速启动指南

### 1. 环境准备
- Python `>= 3.10`（推荐 3.11+）
- Node.js `>= 18`
- Java `>= 17` + Allure CLI（用于生成 Allure HTML 报告）

### 2. 安装依赖
```bash
# 安装后端依赖与 Playwright Chromium 浏览器
pip install -r backend/requirements.txt
playwright install chromium

# 安装前端依赖并构建生产包（供单进程托管）
npm --prefix frontend install
npm --prefix frontend run build
```

### 3. 一键启动（Windows）
双击项目根目录 `start.bat`（或执行 `powershell -ExecutionPolicy Bypass -File .\start.ps1 -Mode demo`）：
- **测试平台地址**：`http://127.0.0.1:8000`（默认初始账号：`admin` / `123456`）
- **内置演示商城靶场**：`http://127.0.0.1:8000/mall/`

> 提示：首次启动会自动初始化本地 SQLite 数据库（`backend/data/ai_autotest.db`），请在平台【模型与限流设置】中自行填入你的 DeepSeek / 通义千问 / 智谱 / Ollama API Key 并测试连通。

---

## 六、项目目录概览

```text
├── backend/                  # FastAPI 后端、AI 生成/自愈/看门狗/打包引擎与测试套件
│   ├── app/
│   │   ├── routers/          # 鉴权项目、演示商城、定位库、用例生成、执行报告、清理配置路由
│   │   └── services/         # DOM提取、AST守卫、页面门禁、AI生成、执行调度、Allure、打包导出
│   └── tests/                # 19 项单元测试 + Playwright 全生命周期 E2E 测试
├── frontend/                 # Vue 3 + Element Plus + ECharts 严肃工程风 9 页前端
├── demo_mall/                # 内置「星云演示商城」靶场（支持 V1/V2 改版与 3 项缺陷注入）
├── experiments/              # 毕业论文第五章传统 XPath 基准脚本与自动化定量对比脚本
├── start.bat / start.ps1     # Windows 一键双模式启动脚本（单进程演示 / 前后端热更新开发）
├── CHANGELOG.md              # 完整研发演进与工程踩坑实录（V1.0 ~ V3.7）
└── LICENSE                   # PolyForm Noncommercial 1.0.0 非商业许可声明
```

---

## 七、开发历程与致谢

本项目从零到跑通 120 条真实电商用例全量闭环，历经多轮严格审查、真机踩坑与系统性重构，完整的研发心路与排坑记录请查阅 👉 **[CHANGELOG.md（开发日志与演进实录）](./CHANGELOG.md)**。

如果本项目对你的学习或研究有所帮助，欢迎 Star 交流！再次提醒：**请尊重作者劳动成果，严格遵守非商业许可协议，禁止用于任何商业行为。**

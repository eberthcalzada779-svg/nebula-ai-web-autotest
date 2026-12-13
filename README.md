# 智测星云 — 基于 AI 辅助生成的 Web 端自动化测试平台

> **毕业设计开源项目（V3.9）**｜融合 **大模型（LLM）+ 高精度 DOM 上下文蒸馏 + 自定义定位元素库 + Neuro-Symbolic AST 防洗白护栏 + Playwright 读写分离并发执行 + 2 轮渐进自愈 + 五维智能归因 + Allure 双版本报告 + 可审计三方对账反馈包** 的全栈 Web UI 自动化测试工程平台。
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
    B --> C["阶段 1：URL 缓存 + 5 并发预生成<br/>(高精度上下文蒸馏 + 9 条 AST Lint 守卫)"]
    C --> D["阶段 2：读写分离并发真机执行<br/>(看门狗 + 会话隔离 + 2 轮渐进自愈 + AST 断言守恒)"]
    D --> E["物理证据制 blocked + 五维智能归因<br/>(严守零放宽断言，绝不洗白真实站点 Bug)"]
    D --> F["在线/离线单文件 Allure + AST 零依赖 .py + 三方对账 ZIP"]
```

---

## 二、核心功能亮点

- **全栈严肃工程风界面**：Vue 3 + Vite + Element Plus + ECharts，支持**浅色 / 深色 / 跟随系统**三态切换，单进程打包托管一键启动。
- **原始文档 100% 只读保护与批量资产管理**：支持 Excel / CSV / JSON / YAML 导入测试用例与自定义定位元素库，SHA-256 幂等去重，绝不修改用户原文件；支持按页相关度打分匹配与有状态写用例前置入口锚点保留，并提供用例、运行记录与定位元素库全栈批量删除/清空能力。
- **行为感知 DOM 与高精度上下文蒸馏**：Playwright 自动采集 `visible`/`target`/`in_iframe`、WAI-ARIA/启发式可点击控件、多副本可见计数与展开触发器关联，支持 302 负缓存防污染；通过定位库 Top 30 + DOM 剔空 Top 45 蒸馏与免复述模式直降 **~85%** 输入 Token，兼容 **DeepSeek / 通义千问 / 智谱 / 本地 Ollama** 及内置离线演示模式。
- **Neuro-Symbolic 确定性守卫（9 条静态 Lint + AST 断言守恒护栏）**：拦截危险模块调用、废弃/错误 Playwright API、非法混合选择器、`expect_response` 死锁、空壳脚本及非 `finally` 静默 `except: pass` 吞 `assert`；自愈阶段通过代码级 **AST 断言守恒护栏** 封堵删断言、可空正则降级、恒真断言与分支藏匿，守住零洗白底线。
- **双阶段提速与读写分离安全并发调度**：阶段 1 支持批次 URL DOM 缓存与 5 并发预生成；阶段 2 自动区分只读/匿名用例（前端可配 `1~4` 并发，默认 `3`）与有状态写用例（自动串行防竞态），配合独立 Allure 目录原子合并与顶部实时批次总进度看板（`running` 置顶 + ETA）。
- **高可靠看门狗、2 轮渐进自愈与物理证据制归因**：Playwright 软超时 + 子进程硬超时熔断 + Windows `taskkill /F /T` 整棵进程树清剿；支持受双重断言守恒约束的 **2 轮渐进定位自愈**；严格执行物理证据制 `blocked` 判定与环境变量脱敏测试账号注入，真实失败由大模型输出五维诊断。
- **可审计交付产物与 AST 节点级独立导出**：支持在线多文件 Allure、断网可双击打开的单文件离线 HTML、通过 AST 节点级剥离与助手内联（`click_and_follow` / `visible_first`）生成的零平台依赖 `.py` 脚本，以及内置 `00_索引.md`（区分 `auto_rotated` 策略淘汰与异常缺失的三方对账表）与 `reproduce.md` 的 7 类反馈包 ZIP。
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

- **平台自动化回归**：**26 项**后端核心/加固单元测试（`pytest -p no:playwright`）+ Playwright 真机全生命周期 E2E（星云演示商城 V1 通过 → V2 自愈通过 → 缺陷注入精准识别 `site_bug`）+ 带压缩正式前端生产构建全部绿灯通过。
- **真实开源电商（ShopXO）120 条同集三代演进实测**（零造假、零放宽断言、零单站硬编码、云端大模型全程驱动）：

| 版本 | 原始总通过率 `(P+H)/120` | 排除站点真 Bug & 阻塞可自动化通过率 | 全量 120 条耗时 |
| :--- | :---: | :---: | :---: |
| **V3.7** | `50.00%` (60/120) | `52.63%` (60/114) | `50.0 min` |
| **V3.8** | `63.33%` (76/120) | `63.87%` (76/119) | `42.7 min` |
| **V3.9** | **`80.83%` (97/120)** | **`86.61%` (97/112)** | **`21.1 min`（提速 57.8%）** |

  其中 V3.9 终局批次 0 取消、0 幽灵 `blocked`，购物车模块达 `90.9%`，在线 Allure 总报告与可审计反馈包实现三方对账 **0 冲突**。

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
│   └── tests/                # 26 项单元测试 + Playwright 全生命周期 E2E 测试
├── frontend/                 # Vue 3 + Element Plus + ECharts 严肃工程风 9 页前端
├── demo_mall/                # 内置「星云演示商城」靶场（支持 V1/V2 改版与 3 项缺陷注入）
├── experiments/              # 毕业论文第五章传统 XPath 基准脚本与自动化定量对比脚本
├── start.bat / start.ps1     # Windows 一键双模式启动脚本（单进程演示 / 前后端热更新开发）
├── CHANGELOG.md              # 完整研发演进与工程踩坑实录（V3.4 ~ V3.9）
└── LICENSE                   # PolyForm Noncommercial 1.0.0 非商业许可声明
```

---

## 七、开发历程与致谢

本项目从零到跑通 120 条真实电商用例全量闭环，历经多轮严格审查、真机踩坑与系统性重构，完整的研发心路与排坑记录请查阅 👉 **[CHANGELOG.md（开发日志与演进实录）](./CHANGELOG.md)**。

如果本项目对你的学习或研究有所帮助，欢迎 Star 交流！再次提醒：**请尊重作者劳动成果，严格遵守非商业许可协议，禁止用于任何商业行为。**

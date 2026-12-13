<template>
  <div>
    <div class="page-header">
      <div>
        <h2 class="page-title">实时执行监控与任务调度中心</h2>
        <p class="page-sub">按需 1.5s 轮询 + SSE 流式日志、双模式停止与断点续跑、五维错误归因、零依赖独立 .py 脚本导出与 7 类反馈包</p>
      </div>
      <div style="display: flex; gap: 8px; flex-wrap: wrap">
        <el-button plain @click="exportRuns('xlsx')">导出执行表 (Excel)</el-button>
        <el-button plain @click="exportRuns('csv')">导出 (CSV)</el-button>
        <el-button type="primary" plain :disabled="!selectedRunIds.length" @click="openZipDialog">
          <el-icon style="margin-right: 4px"><Box /></el-icon>打包反馈 ZIP ({{ selectedRunIds.length }})
        </el-button>
        <el-button type="danger" plain @click="emergencyAbort">
          <el-icon style="margin-right: 4px"><Warning /></el-icon>紧急中止全部并清理浏览器
        </el-button>
      </div>
    </div>

    <!-- 顶部批次总进度可视化看板（彻底根治 120 条倒序排队假卡死体验） -->
    <div v-if="batchSummary" class="page-card" style="margin-bottom: 14px; border-left: 3px solid var(--text-primary)">
      <div style="display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; margin-bottom: 10px">
        <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap">
          <span class="status-pill" :class="batchSummary.phase === 'finished' ? 'pass' : 'run'">
            <span class="dot"></span>{{ batchSummary.phase_label }}
          </span>
          <span class="mono" style="font-size: 12px; color: var(--text-muted)">批次 {{ batchSummary.batch_id }}</span>
          <span v-if="batchSummary.current_case_title" style="font-size: 12.5px; color: var(--text-secondary)">
            当前：<strong>{{ batchSummary.current_case_title }}</strong>
          </span>
          <span v-if="batchSummary.eta_seconds > 0" class="mono" style="font-size: 12px; color: var(--text-muted)">
            均耗 {{ batchSummary.avg_sec_per_case }}s/条 · 预计剩余约 {{ formatEta(batchSummary.eta_seconds) }}
          </span>
        </div>
        <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
          <el-button
            v-if="batchSummary.allure_url"
            size="small"
            type="primary"
            plain
            @click="openUrl(batchSummary.allure_url)"
          >
            在线查看批次 Allure 总报告
          </el-button>
          <el-button size="small" plain @click="selectCurrentBatchAndZip">
            一键打包本批次 ({{ batchSummary.total }} 条)
          </el-button>
        </div>
      </div>
      <el-progress
        :percentage="batchSummary.percent"
        :status="batchSummary.phase === 'finished' ? (batchSummary.failed > 0 ? 'warning' : 'success') : ''"
        :stroke-width="10"
      />
      <div style="display: flex; gap: 10px; flex-wrap: wrap; margin-top: 10px; font-size: 12px">
        <span class="status-pill pass">通过 {{ batchSummary.passed }}</span>
        <span class="status-pill warn">AI 自愈通过 {{ batchSummary.healed_passed }}</span>
        <span class="status-pill fail">失败/异常 {{ batchSummary.failed }}</span>
        <span class="status-pill warn">环境跳过 {{ batchSummary.blocked }}</span>
        <span class="status-pill">排队等待 {{ batchSummary.pending }}</span>
        <span v-if="batchSummary.cancelled > 0" class="status-pill">已取消/暂停 {{ batchSummary.cancelled }}</span>
      </div>
    </div>

    <!-- 实时执行状态监控表 -->
    <div class="page-card">
      <div class="section-bar">
        <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap">
          <h3 class="section-title">实时执行队列与历史结果</h3>
          <span v-if="hasActive" class="status-pill run"><span class="dot"></span>监控轮询激活中 (1.5s)</span>
          <span v-else class="status-pill"><span class="dot"></span>队列空闲</span>
          <el-radio-group v-model="runStatusFilter" size="small" @change="loadRuns">
            <el-radio-button value="全部">全部</el-radio-button>
            <el-radio-button value="running">执行中</el-radio-button>
            <el-radio-button value="passed">通过</el-radio-button>
            <el-radio-button value="healed_passed">自愈</el-radio-button>
            <el-radio-button value="failed">失败</el-radio-button>
            <el-radio-button value="blocked">跳过</el-radio-button>
            <el-radio-button value="pending">排队</el-radio-button>
          </el-radio-group>
        </div>
        <div style="display: flex; align-items: center; gap: 8px">
          <el-button
            size="small"
            type="danger"
            plain
            :disabled="!selectedRunIds.length"
            :loading="deletingRuns"
            @click="batchDeleteRuns"
          >
            批量删除 ({{ selectedRunIds.length }})
          </el-button>
          <el-button size="small" plain @click="loadRuns">刷新状态</el-button>
        </div>
      </div>

      <el-table ref="runsTableRef" :data="runs" :row-key="(r) => r.id" border @selection-change="onRunSelectionChange">
        <el-table-column type="selection" width="44" />
        <el-table-column label="运行编号 / 批次" width="200">
          <template #default="{ row }">
            <div class="mono" style="font-weight: 600; font-size: 12px">{{ row.run_code }}</div>
            <div v-if="row.batch_id" class="mono" style="font-size: 11px; color: var(--text-muted)">{{ row.batch_id }}</div>
          </template>
        </el-table-column>
        <el-table-column label="测试内容" min-width="200">
          <template #default="{ row }">
            <span class="status-pill" style="margin-right: 6px">{{ row.module_name }}</span>
            <span>{{ row.case_title }}</span>
          </template>
        </el-table-column>
        <el-table-column label="进度与当前阶段" min-width="200">
          <template #default="{ row }">
            <el-progress :percentage="row.progress_percent" :status="progressStatus(row.status)" :stroke-width="6" />
            <div style="font-size: 12px; color: var(--text-secondary); margin-top: 4px">{{ row.current_step }}</div>
          </template>
        </el-table-column>
        <el-table-column label="状态与五维归因" width="185">
          <template #default="{ row }">
            <div style="display: flex; flex-direction: column; align-items: flex-start; gap: 4px">
              <span class="status-pill" :class="statusPillClass(row.status)">
                <span class="dot"></span>{{ statusLabel(row.status) }}
              </span>
              <span
                v-if="row.failure_category && row.failure_category !== 'none'"
                class="status-pill"
                :class="categoryPillClass(row.failure_category)"
              >
                {{ categoryLabel(row.failure_category) }}
              </span>
              <span class="mono" style="font-size: 11px; color: var(--text-muted)">耗时 {{ row.duration_sec }}s</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="控制与产物操作" min-width="310" fixed="right">
          <template #default="{ row }">
            <div style="display: flex; flex-wrap: wrap; gap: 4px">
              <template v-if="row.status === 'running' || row.status === 'pending'">
                <el-button size="small" plain @click="stopBatch(row.batch_id, 'graceful')">优雅停止</el-button>
                <el-button size="small" type="danger" plain @click="stopBatch(row.batch_id, 'force')">强制终止</el-button>
              </template>
              <el-button
                v-if="row.status === 'paused' || row.status === 'interrupted'"
                size="small"
                type="primary"
                @click="resumeBatch(row.batch_id)"
              >
                断点续跑
              </el-button>
              <el-button v-if="row.log_exists" size="small" plain @click="openSseLog(row)">实时日志</el-button>
              <el-button v-if="row.log_exists" size="small" link type="primary" @click="downloadLog(row)">下日志</el-button>
              <el-button v-if="row.has_standalone_script" size="small" link type="primary" @click="downloadRunScript(row)">独立 .py</el-button>
              <el-button v-if="row.allure_exists" size="small" link type="primary" @click="openAllure(row)">在线 Allure</el-button>
              <el-button v-if="row.can_generate_offline_allure" size="small" link type="primary" @click="downloadOfflineAllure(row)">离线 Allure</el-button>
              <el-button v-if="row.healing" size="small" plain @click="openHealDialog(row)">自愈 Diff</el-button>
              <el-button size="small" link type="danger" @click="deleteRun(row)">删除</el-button>
            </div>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <!-- 用例库勾选批量执行与参数控制 -->
    <div class="page-card">
      <div class="section-bar">
        <div>
          <h3 class="section-title">测试用例库 · 勾选顺序串行执行</h3>
          <p class="page-sub">多选执行自动串行防污染并合并生成 1 份套件总 Allure 报告；无脚本用例自动串联 DOM 感知与 AI 生成</p>
        </div>
        <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
          <el-button
            type="danger"
            plain
            :disabled="!selectedCaseIds.length"
            :loading="deletingCases"
            @click="batchDeleteCases"
          >
            批量删除 ({{ selectedCaseIds.length }})
          </el-button>
          <el-button type="primary" :disabled="!selectedCaseIds.length" @click="startSelectedCases">
            <el-icon style="margin-right: 4px"><VideoPlay /></el-icon>执行已选 {{ selectedCaseIds.length }} 条用例
          </el-button>
        </div>
      </div>

      <div class="toolbar-strip">
        <div style="display: flex; align-items: center; gap: 6px">
          <span style="font-size: 12.5px; font-weight: 600">速度模式：</span>
          <el-radio-group v-model="runOpts.slow_mo_ms" size="small">
            <el-radio-button :value="0">极速 (0ms)</el-radio-button>
            <el-radio-button :value="200">标准 (200ms)</el-radio-button>
            <el-radio-button :value="600">慢动作演示 (600ms)</el-radio-button>
          </el-radio-group>
        </div>
        <div style="display: flex; align-items: center; gap: 6px; font-size: 12.5px">
          <span>用例冷却(秒)：</span>
          <el-input-number v-model="runOpts.cooldown_sec" :min="0" :max="10" :step="0.5" size="small" style="width: 96px" />
        </div>
        <div
          style="display: flex; align-items: center; gap: 6px; font-size: 12.5px"
          title="纯只读/匿名用例按此并发数隔离提速；加购/删改/下单/退登等有状态写操作用例自动串行零冲突"
        >
          <span>只读并发：</span>
          <el-input-number v-model="runOpts.concurrency" :min="1" :max="4" :step="1" size="small" style="width: 84px" />
        </div>
        <el-checkbox v-model="runOpts.healing_enabled">启用定位失效 AI 自愈</el-checkbox>
        <el-checkbox v-model="runOpts.headless">无头静默运行</el-checkbox>
        <el-checkbox v-model="runOpts.preflight_check">批跑前会话与拦截门禁</el-checkbox>
        <el-checkbox v-model="runOpts.auto_reset_mall">执行前自动重置演示商城</el-checkbox>
      </div>

      <el-table ref="casesTableRef" :data="cases" :row-key="(c) => c.id" border @selection-change="onCaseSelectionChange">
        <el-table-column type="selection" width="44" />
        <el-table-column prop="module_name" label="功能模块" width="130" />
        <el-table-column label="用例标题" min-width="240">
          <template #default="{ row }">
            <span>{{ row.title }}</span>
            <span v-if="row.script_stale" class="status-pill warn" style="margin-left: 6px">建议重新生成</span>
            <span v-if="!row.has_script" class="status-pill" style="margin-left: 6px">待自动生成</span>
          </template>
        </el-table-column>
        <el-table-column prop="expected_result" label="预期结果" min-width="200" show-overflow-tooltip />
        <el-table-column label="脚本与版本" width="210" fixed="right">
          <template #default="{ row }">
            <el-button size="small" link type="primary" @click="openVersions(row)">版本回滚</el-button>
            <el-button v-if="row.has_script" size="small" link type="primary" @click="downloadCaseScript(row)">独立 .py</el-button>
            <el-button size="small" link type="danger" @click="deleteCase(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <!-- 弹窗1：SSE 实时流式日志查看器 -->
    <el-dialog v-model="logDialogVisible" :title="`运行日志终端 — ${activeLogRun?.run_code || ''}`" width="78%" @close="closeSse">
      <div v-if="activeLogRun?.doc_revision_advice" class="toolbar-strip" style="border-color: var(--status-warn-bd)">
        <span class="status-pill warn">修订建议</span>
        <span style="font-size: 13px">{{ activeLogRun.doc_revision_advice }}</span>
      </div>
      <div class="code-viewer" ref="logBoxRef">{{ liveLogText || '正在连接 SSE 日志流...' }}</div>
      <template #footer>
        <el-button v-if="activeLogRun" plain @click="downloadLog(activeLogRun)">下载完整 .log</el-button>
        <el-button type="primary" @click="logDialogVisible = false">关闭</el-button>
      </template>
    </el-dialog>

    <!-- 弹窗2：AI 自愈对比与人工确认更新平台库 -->
    <el-dialog v-model="healDialogVisible" title="AI 定位自愈差异对比与原文档修订建议" width="76%">
      <div class="toolbar-strip">
        <span class="status-pill pass">只读保护生效</span>
        <span style="font-size: 12.5px; color: var(--text-secondary)">
          平台严禁修改您上传的原始文档。您可照下方建议自行修订本地原文档，或手动确认是否更新平台内部记录。
        </span>
      </div>
      <div v-if="activeHealRun?.healing" style="font-size: 13px; line-height: 1.7">
        <div><strong>失效原定位：</strong><code>{{ activeHealRun.healing.failed_locator }}</code> → <strong>自愈新定位：</strong><code>{{ activeHealRun.healing.suggested_locator }}</code></div>
        <div><strong>自愈说明：</strong>{{ activeHealRun.healing.heal_reason }}</div>
        <div style="color: var(--status-warn); margin-bottom: 12px"><strong>原文档修订建议：</strong>{{ activeHealRun.healing.doc_revision_advice }}</div>
        <el-row :gutter="12">
          <el-col :span="12">
            <div style="font-weight: 600; color: var(--status-fail); margin-bottom: 6px; font-size: 12.5px">原执行脚本</div>
            <pre class="code-viewer" style="max-height: 300px">{{ activeHealRun.healing.old_script }}</pre>
          </el-col>
          <el-col :span="12">
            <div style="font-weight: 600; color: var(--status-pass); margin-bottom: 6px; font-size: 12.5px">AI 自愈后通过脚本</div>
            <pre class="code-viewer" style="max-height: 300px">{{ activeHealRun.healing.patched_script }}</pre>
          </el-col>
        </el-row>
      </div>
      <template #footer>
        <el-button plain @click="applyHealing(true, false)">手动确认：仅更新平台脚本</el-button>
        <el-button type="primary" @click="applyHealing(true, true)">手动确认：同步更新平台脚本与定位库</el-button>
        <el-button @click="healDialogVisible = false">保持原状关闭</el-button>
      </template>
    </el-dialog>

    <!-- 弹窗3：自定义 7 类反馈 ZIP 打包（支持精准子集/整批双模式与严格三方对账） -->
    <el-dialog v-model="zipDialogVisible" title="自定义打包下载可审计测试反馈包 (.zip)" width="580px">
      <p style="margin-top: 0; font-size: 13px; color: var(--text-secondary)">
        已选中 <strong class="mono">{{ selectedRunIds.length }}</strong> 条执行记录（其中真实执行 <strong class="mono">{{ selectedRealExecutedCount }}</strong> 条）；压缩包将自动附带 <code class="mono">00_索引.md</code>（三方对账表）与 <code class="mono">reproduce.md</code>（复现手册）：
      </p>
      <el-alert
        v-if="selectedRunIds.length > 0 && selectedRealExecutedCount === 0"
        type="warning"
        :closable="false"
        show-icon
        style="margin-bottom: 12px"
        title="当前勾选的全部记录均未真实执行（均为门禁拦截 blocked 或已取消），导出的反馈包仅含拦截证据，不具备业务通过率交付价值；建议先在【被测项目与靶场】重新捕获有效登录态后再重跑。"
      />
      <div class="toolbar-strip" style="margin-bottom: 12px; flex-direction: column; align-items: flex-start; gap: 8px">
        <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
          <span style="font-size: 12.5px; font-weight: 600">打包范围：</span>
          <el-radio-group v-model="zipOpts.pack_mode" size="small">
            <el-radio-button value="selected">仅已选 {{ selectedRunIds.length }} 条（Allure 按子集精准对齐）</el-radio-button>
            <el-radio-button value="full_batch">扩展为整批完整打包（含全批次对账）</el-radio-button>
          </el-radio-group>
        </div>
        <el-checkbox v-model="zipOpts.strict_reconcile">严格三方对账模式（非取消项若缺失日志/Allure 或状态冲突则拒绝导出）</el-checkbox>
      </div>
      <div style="display: flex; flex-direction: column; gap: 10px">
        <el-checkbox v-model="zipOpts.include_allure_offline">1. 离线单文件 Allure 报告（按入包记录精准过滤 + 含环境配置元数据）</el-checkbox>
        <el-checkbox v-model="zipOpts.include_test_log">2. 详细运行日志 .log（含门禁探测/目标地址区分与修订建议）</el-checkbox>
        <el-checkbox v-model="zipOpts.include_screenshots">3. Playwright 步骤、失败与门禁拦截页证据截图</el-checkbox>
        <el-checkbox v-model="zipOpts.include_test_cases">4. 结构化测试用例明细 Excel + JSON（对外交付建议不勾选，防泄露原始文档）</el-checkbox>
        <el-checkbox v-model="zipOpts.include_standalone_scripts">5. 零平台依赖独立可运行 .py 脚本（AST 自检过滤空壳，仅导可执行脚本）</el-checkbox>
        <el-checkbox v-model="zipOpts.include_scripts_diff">6. AI 自愈前后 Diff 与原文档修订清单</el-checkbox>
        <el-checkbox v-model="zipOpts.include_summary_table">7. 执行结果汇总 Excel 表（含是否真实执行/断言数/自愈轮次，blocked 进度标 N/A）</el-checkbox>
      </div>
      <template #footer>
        <el-button @click="zipDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="zipping" @click="doDownloadZip">对账打包并下载 .zip</el-button>
      </template>
    </el-dialog>

    <!-- 弹窗4：脚本版本快照回滚 -->
    <el-dialog v-model="verDialogVisible" :title="`脚本版本快照（最近 10 版）— ${verCaseTitle}`" width="70%">
      <el-table :data="versions" size="small" border>
        <el-table-column prop="version_no" label="版本" width="75">
          <template #default="{ row }"><span class="mono">v{{ row.version_no }}</span></template>
        </el-table-column>
        <el-table-column prop="change_source" label="变更来源" width="140">
          <template #default="{ row }"><span class="mono">{{ row.change_source }}</span></template>
        </el-table-column>
        <el-table-column prop="change_note" label="变更说明" min-width="200" />
        <el-table-column prop="created_at" label="时间" width="160">
          <template #default="{ row }"><span class="mono">{{ row.created_at }}</span></template>
        </el-table-column>
        <el-table-column label="操作" width="100">
          <template #default="{ row }">
            <el-button size="small" type="primary" link @click="doRollback(row)">回滚此版</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, computed, watch, onMounted, onBeforeUnmount, nextTick } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import http, { downloadWithAuth, getToken } from '../api/http'

const props = defineProps({ projectId: Number })
const runs = ref([])
const cases = ref([])
const hasActive = ref(false)
const batchSummary = ref(null)
const runStatusFilter = ref('全部')
const runsTableRef = ref(null)
const casesTableRef = ref(null)
const selectedRunIds = ref([])
const selectedRealExecutedCount = computed(() => {
  const idSet = new Set(selectedRunIds.value)
  return runs.value.filter(
    (r) => idSet.has(r.id) && ['passed', 'healed_passed', 'failed', 'error'].includes(r.status)
  ).length
})
const selectedCaseIds = ref([])
const deletingRuns = ref(false)
const deletingCases = ref(false)
let pollTimer = null

const runOpts = reactive({
  slow_mo_ms: 200,
  cooldown_sec: 0.5,
  concurrency: 3,
  healing_enabled: true,
  headless: true,
  preflight_check: true,
  auto_reset_mall: true
})

const logDialogVisible = ref(false)
const activeLogRun = ref(null)
const liveLogText = ref('')
const logBoxRef = ref(null)
let sseSource = null

const healDialogVisible = ref(false)
const activeHealRun = ref(null)

const zipDialogVisible = ref(false)
const zipping = ref(false)
const zipOpts = reactive({
  pack_mode: 'selected',
  strict_reconcile: false,
  include_allure_offline: true,
  include_test_log: true,
  include_screenshots: true,
  include_test_cases: false,
  include_standalone_scripts: true,
  include_scripts_diff: true,
  include_summary_table: true
})

const verDialogVisible = ref(false)
const verCaseId = ref(null)
const verCaseTitle = ref('')
const versions = ref([])

async function loadRuns() {
  const res = await http.get('/api/runs', {
    params: {
      project_id: props.projectId || undefined,
      status: runStatusFilter.value === '全部' ? '' : runStatusFilter.value,
      limit: 200
    }
  })
  runs.value = res.data.items || []
  hasActive.value = !!res.data.has_active
  batchSummary.value = res.data.active_batch_summary || null
  syncPollTimer()
}

function formatEta(sec) {
  const s = Math.max(0, Number(sec || 0))
  const m = Math.floor(s / 60)
  const r = s % 60
  return m > 0 ? `${m}分${r}秒` : `${r}秒`
}

function openUrl(url) {
  if (url) window.open(url, '_blank')
}

function selectCurrentBatchAndZip() {
  if (!batchSummary.value || !batchSummary.value.batch_run_ids?.length) return
  selectedRunIds.value = [...batchSummary.value.batch_run_ids]
  zipOpts.pack_mode = 'full_batch'
  zipDialogVisible.value = true
}

function syncPollTimer() {
  if (hasActive.value && !pollTimer) {
    pollTimer = setInterval(loadRuns, 1500)
  } else if (!hasActive.value && pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

async function loadCases() {
  if (!props.projectId) return
  const res = await http.get('/api/cases', { params: { project_id: props.projectId } })
  cases.value = res.data || []
}

function onRunSelectionChange(rows) {
  selectedRunIds.value = rows.map((r) => r.id)
}
function onCaseSelectionChange(rows) {
  selectedCaseIds.value = rows.map((r) => r.id)
}

async function startSelectedCases() {
  const res = await http.post('/api/runs/start', {
    project_id: props.projectId,
    case_ids: selectedCaseIds.value,
    ...runOpts
  })
  ElMessage.success(res.message)
  await loadRuns()
}

async function stopBatch(batchId, mode) {
  const res = await http.post('/api/runs/stop', { batch_id: batchId, mode })
  ElMessage.warning(res.message)
  loadRuns()
}

async function resumeBatch(batchId) {
  const res = await http.post('/api/runs/resume', { batch_id: batchId })
  ElMessage.success(res.message)
  loadRuns()
}

async function emergencyAbort() {
  await ElMessageBox.confirm('将立即强杀全部运行中的测试子进程及残留浏览器，是否确认执行？', '紧急中止确认', { type: 'error' })
  const res = await http.post('/api/runs/emergency-abort')
  ElMessage.warning(res.message)
  loadRuns()
}

function openSseLog(row) {
  closeSse()
  activeLogRun.value = row
  liveLogText.value = ''
  logDialogVisible.value = true

  if (row.status === 'running' || row.status === 'pending') {
    const token = encodeURIComponent(getToken())
    sseSource = new EventSource(`/api/runs/${row.id}/log/stream?token=${token}`)
    sseSource.onmessage = async (ev) => {
      try {
        const obj = JSON.parse(ev.data)
        liveLogText.value += obj.line + '\n'
        await nextTick()
        if (logBoxRef.value) logBoxRef.value.scrollTop = logBoxRef.value.scrollHeight
      } catch {}
    }
    sseSource.addEventListener('done', () => {
      closeSse()
      loadRuns()
    })
    sseSource.onerror = () => closeSse()
  } else {
    http.get(`/api/runs/${row.id}/log/content`).then((res) => {
      liveLogText.value = res.data.content || ''
    })
  }
}

function closeSse() {
  if (sseSource) {
    sseSource.close()
    sseSource = null
  }
}

function downloadLog(row) {
  downloadWithAuth(`/api/runs/${row.id}/log/download`, `测试日志_${row.run_code}.log`)
}

function downloadRunScript(row) {
  downloadWithAuth(`/api/runs/${row.id}/standalone-script`, `test_${row.run_code}_独立脚本.py`)
}

function downloadCaseScript(row) {
  downloadWithAuth(`/api/cases/${row.id}/standalone-script`, `test_case_${row.id}.py`)
}

function openAllure(row) {
  window.open(row.allure_url, '_blank')
}

function downloadOfflineAllure(row) {
  ElMessage.info('正在按需生成 --single-file 离线单文件 Allure HTML...')
  downloadWithAuth(`/api/reports/allure/${row.id}/offline`, `Allure离线报告_${row.run_code}.html`)
}

function openHealDialog(row) {
  activeHealRun.value = row
  healDialogVisible.value = true
}

async function applyHealing(applyCase, applyLoc) {
  const res = await http.post(`/api/runs/${activeHealRun.value.id}/healing/apply`, {
    apply_to_case: applyCase,
    apply_to_locator: applyLoc
  })
  ElMessage.success(res.message)
  healDialogVisible.value = false
  loadCases()
}

async function deleteRun(row) {
  await ElMessageBox.confirm(`确认彻底删除执行记录 ${row.run_code} 及关联磁盘文件？`, '确认删除', { type: 'warning' })
  const res = await http.delete(`/api/runs/${row.id}`)
  ElMessage.success(res.message || '已彻底删除')
  loadRuns()
}

async function batchDeleteRuns() {
  if (!selectedRunIds.value.length) return
  const count = selectedRunIds.value.length
  await ElMessageBox.confirm(
    `确认彻底批量删除已勾选的 ${count} 条执行记录及其关联日志、截图、临时脚本与对应 Allure 报告？此操作不可恢复。`,
    '批量彻底删除确认',
    { type: 'warning', confirmButtonText: '确认彻底删除', cancelButtonText: '取消' }
  )
  deletingRuns.value = true
  try {
    const res = await http.post('/api/runs/batch-delete', { run_ids: selectedRunIds.value })
    ElMessage.success(res.message || `已彻底删除 ${count} 条执行记录`)
    runsTableRef.value?.clearSelection()
    selectedRunIds.value = []
    await loadRuns()
  } finally {
    deletingRuns.value = false
  }
}

async function deleteCase(row) {
  await ElMessageBox.confirm(`确认彻底删除测试用例“${row.title}”及其关联执行记录与磁盘产物（原上传文档不受影响）？`, '确认删除', { type: 'warning' })
  const res = await http.delete(`/api/cases/${row.id}`)
  ElMessage.success(res.message || '用例已彻底删除')
  await Promise.all([loadCases(), loadRuns()])
}

async function batchDeleteCases() {
  if (!selectedCaseIds.value.length) return
  const count = selectedCaseIds.value.length
  await ElMessageBox.confirm(
    `确认彻底批量删除已勾选的 ${count} 条测试用例，并同步清理其关联的历史执行记录、脚本快照与磁盘物理产物？（原始上传文档保持 100% 只读不受影响）`,
    '批量彻底删除确认',
    { type: 'warning', confirmButtonText: '确认彻底删除', cancelButtonText: '取消' }
  )
  deletingCases.value = true
  try {
    const res = await http.post('/api/cases/batch-delete', { case_ids: selectedCaseIds.value })
    ElMessage.success(res.message || `已彻底删除 ${count} 条测试用例`)
    casesTableRef.value?.clearSelection()
    selectedCaseIds.value = []
    await Promise.all([loadCases(), loadRuns()])
  } finally {
    deletingCases.value = false
  }
}

async function openVersions(row) {
  verCaseId.value = row.id
  verCaseTitle.value = row.title
  const res = await http.get(`/api/cases/${row.id}/versions`)
  versions.value = res.data || []
  verDialogVisible.value = true
}

async function doRollback(ver) {
  const res = await http.post(`/api/cases/${verCaseId.value}/versions/${ver.id}/rollback`)
  ElMessage.success(res.message)
  verDialogVisible.value = false
  loadCases()
}

function exportRuns(fmt) {
  downloadWithAuth(`/api/runs/export-table?project_id=${props.projectId || ''}&fmt=${fmt}`, `测试执行进度表.${fmt}`)
}

function openZipDialog() {
  zipDialogVisible.value = true
}

async function doDownloadZip() {
  zipping.value = true
  try {
    await downloadWithAuth('/api/exports/feedback-zip', '测试反馈包.zip', 'POST', {
      run_ids: selectedRunIds.value,
      ...zipOpts
    })
    ElMessage.success('自定义反馈压缩包已开始下载')
    zipDialogVisible.value = false
  } finally {
    zipping.value = false
  }
}

function progressStatus(st) {
  if (st === 'passed' || st === 'healed_passed') return 'success'
  if (st === 'failed' || st === 'error') return 'exception'
  if (st === 'paused' || st === 'interrupted' || st === 'blocked') return 'warning'
  return ''
}

function statusPillClass(st) {
  if (st === 'passed') return 'pass'
  if (st === 'healed_passed' || st === 'paused' || st === 'interrupted' || st === 'blocked') return 'warn'
  if (st === 'failed' || st === 'error') return 'fail'
  if (st === 'running') return 'run'
  return ''
}

function statusLabel(st) {
  return {
    pending: '队列等待',
    running: '正在执行',
    paused: '已优雅暂停',
    cancelled: '已终止',
    interrupted: '中断待续跑',
    blocked: '环境拦截跳过',
    passed: '执行通过',
    healed_passed: 'AI 自愈通过',
    failed: '执行失败',
    error: '运行异常'
  }[st] || st
}

function categoryPillClass(cat) {
  if (cat === 'healed_passed' || cat === 'env_blocked') return 'warn'
  if (cat === 'site_bug' || cat === 'locator_doc_error' || cat === 'case_doc_error') return 'fail'
  return ''
}

function categoryLabel(cat) {
  return {
    env_blocked: '安全验证/会话拦截',
    locator_doc_error: '定位文档错误',
    case_doc_error: '用例/脚本校验错误',
    site_bug: '网站真实缺陷',
    healed_passed: '自愈代为通过',
    env_error: '环境/地址异常'
  }[cat] || cat
}

watch(() => props.projectId, () => {
  loadRuns()
  loadCases()
})

onMounted(() => {
  loadRuns()
  loadCases()
})

onBeforeUnmount(() => {
  if (pollTimer) clearInterval(pollTimer)
  closeSse()
})
</script>

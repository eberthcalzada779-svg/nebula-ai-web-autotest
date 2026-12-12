<template>
  <div>
    <div class="page-header">
      <div>
        <h2 class="page-title">用例智能分析与脚本生成工作台</h2>
        <p class="page-sub">上传用例文档调用第三方大模型分析推荐测试策略（支持预览打勾统计），或通过自然语言结合实时精简 DOM 双产出安全脚本</p>
      </div>
      <div style="display: flex; gap: 8px; flex-wrap: wrap">
        <el-button plain @click="downloadCaseTemplate('xlsx')">Excel 模板</el-button>
        <el-button plain @click="exportProjectCases('xlsx')">导出用例 (Excel)</el-button>
        <el-button plain @click="exportProjectCases('json')">导出 (JSON)</el-button>
      </div>
    </div>

    <el-tabs v-model="activeTab" type="border-card">
      <el-tab-pane label="上传测试用例 · AI 分析与预览打勾" name="upload">
        <div class="toolbar-strip">
          <el-upload :show-file-list="false" :http-request="handleUploadCases" accept=".xlsx,.xls,.csv,.json">
            <el-button type="primary" :loading="uploading">
              <el-icon style="margin-right: 4px"><Upload /></el-icon>上传测试用例文档 (Excel / CSV / JSON)
            </el-button>
          </el-upload>
          <el-checkbox v-model="autoAiAnalyze">上传后自动调用第三方大模型 API 分析并推荐测试范围（>20条自动分批限流）</el-checkbox>
        </div>

        <div v-if="uploadRes" class="analysis-banner">
          <div class="section-bar" style="margin-bottom: 6px">
            <span class="status-pill" :class="uploadRes.invalid_rows ? 'warn' : 'pass'">
              <span class="dot"></span>{{ uploadRes.original_filename }} · 只读原件已归档
            </span>
            <span class="mono" style="font-size: 12px; color: var(--text-muted)">
              TOTAL {{ uploadRes.total_rows }} / VALID {{ uploadRes.valid_rows }} / INVALID {{ uploadRes.invalid_rows }}
              <template v-if="uploadRes.updated_count"> / 幂等复用 {{ uploadRes.updated_count }}</template>
            </span>
          </div>
          <div style="font-size: 13px; color: var(--text-primary); line-height: 1.6">
            {{ uploadRes.analysis?.summary }}
          </div>
          <div style="font-size: 12.5px; color: var(--text-secondary); margin-top: 4px">
            策略建议：{{ uploadRes.analysis?.recommended_strategy }}
            <span v-if="uploadRes.analysis?.fallback_notice" style="color: var(--status-warn)"> ｜ {{ uploadRes.analysis.fallback_notice }}</span>
          </div>
        </div>

        <div v-if="uploadRes?.validation_errors?.length" class="page-card" style="border-color: var(--status-fail-bd)">
          <div class="section-bar">
            <h4 class="section-title" style="color: var(--status-fail)">
              发现 {{ uploadRes.validation_errors.length }} 条不规范异常行（已跳过，未阻塞合法条目）
            </h4>
          </div>
          <el-table :data="uploadRes.validation_errors" size="small" border>
            <el-table-column prop="row_no" label="出错行号" width="90">
              <template #default="{ row }"><span class="mono">L{{ row.row_no }}</span></template>
            </el-table-column>
            <el-table-column prop="title" label="用例标题" width="220" />
            <el-table-column label="错误原因（请自行修订原文档）">
              <template #default="{ row }"><span style="color: var(--status-fail)">{{ row.errors.join('；') }}</span></template>
            </el-table-column>
          </el-table>
        </div>

        <div v-if="previewCases.length" class="page-card" style="margin-bottom: 0">
          <div class="toolbar-strip" style="justify-content: space-between">
            <div style="display: flex; gap: 8px; flex-wrap: wrap; align-items: center">
              <span style="font-size: 12.5px; font-weight: 600">选测策略：</span>
              <el-button type="primary" size="small" @click="selectAiRecommended">仅选 AI 建议必测 ({{ recommendedCount }})</el-button>
              <el-button size="small" plain @click="selectAllPreview">全部都测 ({{ previewCases.length }})</el-button>
              <el-button size="small" plain @click="clearPreviewSelection">清空</el-button>
              <el-divider direction="vertical" />
              <span style="font-size: 12px; color: var(--text-muted)">按模块勾选：</span>
              <button
                v-for="(cnt, mod) in moduleCounts"
                :key="mod"
                class="mod-chip"
                @click="selectByModule(mod)"
              >
                + {{ mod }} <span class="mono">({{ cnt }})</span>
              </button>
            </div>
            <span class="status-pill pass mono">已勾选 {{ selectedPreviewIds.length }} / {{ previewCases.length }}</span>
          </div>

          <el-table ref="previewTableRef" :data="previewCases" border @selection-change="onPreviewSelectionChange">
            <el-table-column type="selection" width="46" />
            <el-table-column prop="row_no" label="行号" width="70">
              <template #default="{ row }"><span class="mono">L{{ row.row_no }}</span></template>
            </el-table-column>
            <el-table-column prop="module_name" label="功能模块" width="130" />
            <el-table-column prop="priority" label="级别" width="75">
              <template #default="{ row }">
                <span class="status-pill mono" :class="row.priority === 'P0' ? 'fail' : row.priority === 'P1' ? 'warn' : ''">
                  {{ row.priority }}
                </span>
              </template>
            </el-table-column>
            <el-table-column label="推荐结论" width="145">
              <template #default="{ row }">
                <div style="display: flex; flex-direction: column; align-items: flex-start; gap: 3px">
                  <span class="status-pill" :class="row.recommend_run ? 'pass' : ''">
                    <span class="dot"></span>{{ row.recommend_run ? '建议必测' : '按需选测' }}
                  </span>
                  <span v-if="row.automation_feasibility" style="font-size: 11px; color: var(--text-muted)">
                    {{ row.automation_feasibility }}
                  </span>
                </div>
              </template>
            </el-table-column>
            <el-table-column prop="title" label="测试用例标题" min-width="200" />
            <el-table-column prop="recommend_reason" label="AI 策略依据与编写体检提醒" min-width="240">
              <template #default="{ row }">
                <div>{{ row.recommend_reason }}</div>
                <div v-for="(w, i) in row.quality_warnings || []" :key="i" style="color: var(--status-warn); font-size: 12px; margin-top: 2px">
                  [编写提醒] {{ w }}
                </div>
              </template>
            </el-table-column>
          </el-table>

          <div style="margin-top: 14px; display: flex; justify-content: flex-end">
            <el-button type="primary" size="large" :disabled="!selectedPreviewIds.length" @click="runSelectedPreviewCases">
              <el-icon style="margin-right: 6px"><VideoPlay /></el-icon>
              自动生成脚本并执行已勾选的 {{ selectedPreviewIds.length }} 条用例
            </el-button>
          </div>
        </div>
      </el-tab-pane>

      <el-tab-pane label="自然语言 + 多视图 DOM 精简生成" name="generate">
        <el-row :gutter="16">
          <el-col :xs="24" :lg="11">
            <el-form label-position="top">
              <el-form-item label="步骤一：多视图 DOM 精简采集（可选附加子页面 URL，每行一条）">
                <el-input v-model="extraUrlsText" type="textarea" rows="2" placeholder="留空默认扫描当前项目主地址；如需跨页联合扫描请逐行补充 URL" />
                <div style="margin-top: 8px; display: flex; gap: 10px; align-items: center; flex-wrap: wrap">
                  <el-button plain :loading="probing" @click="doProbeDom">执行 DOM 精简探测</el-button>
                  <span v-if="domResult" class="mono" style="font-size: 12px; color: var(--status-pass)">
                    节点 {{ domResult.element_count }} ｜ 压缩率 {{ domResult.compression_ratio_percent }}% ｜ 定位库命中 {{ domResult.matched_user_locator_count }}
                  </span>
                </div>
              </el-form-item>

              <el-form-item label="功能模块">
                <el-input v-model="genForm.module_name" placeholder="例如：购物车与结算" />
              </el-form-item>
              <el-form-item label="用例标题（选填，留空由 AI 自动归纳）">
                <el-input v-model="genForm.title" placeholder="例如：登录加购耳机并核销优惠券下单" />
              </el-form-item>
              <el-form-item label="步骤二：测试需求描述">
                <el-input
                  v-model="genForm.requirement"
                  type="textarea"
                  rows="5"
                  placeholder="请输入自然语言业务操作与预期断言..."
                />
              </el-form-item>
              <el-button type="primary" size="large" :loading="generating" @click="doGenerate">
                <el-icon style="margin-right: 6px"><Cpu /></el-icon>双产出生成（结构化用例 + 安全 Playwright 脚本）
              </el-button>
            </el-form>
          </el-col>

          <el-col :xs="24" :lg="13">
            <div v-if="generatedCase" class="page-card" style="margin-bottom: 0">
              <div class="section-bar">
                <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
                  <strong>{{ generatedCase.title }}</strong>
                  <span class="status-pill pass"><span class="dot"></span>AST 白名单通过</span>
                  <span class="status-pill mono">{{ generatedCase.gen_duration_sec }}s</span>
                </div>
                <div style="display: flex; gap: 6px">
                  <el-button size="small" plain @click="downloadStandalone(generatedCase.id)">导出独立 .py</el-button>
                  <el-button size="small" type="primary" @click="runSingleCase(generatedCase.id)">立即执行</el-button>
                </div>
              </div>
              <el-input v-model="generatedCase.script_code" type="textarea" rows="16" class="mono" />
              <div style="margin-top: 10px; display: flex; justify-content: flex-end">
                <el-button size="small" plain @click="saveEditedScript">保存手工修订（记录新版本快照）</el-button>
              </div>
            </div>
            <el-empty v-else description="在左侧输入需求后点击生成，可预览、编辑并校验安全测试脚本" />
          </el-col>
        </el-row>
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<script setup>
import { ref, reactive, computed, nextTick } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import http, { downloadWithAuth } from '../api/http'

const props = defineProps({ projectId: Number })
const router = useRouter()
const activeTab = ref('upload')
const autoAiAnalyze = ref(true)
const uploading = ref(false)
const uploadRes = ref(null)
const previewCases = ref([])
const selectedPreviewIds = ref([])
const previewTableRef = ref(null)

const extraUrlsText = ref('')
const probing = ref(false)
const domResult = ref(null)
const generating = ref(false)
const genForm = reactive({ module_name: '购物车与结算', title: '', requirement: '' })
const generatedCase = ref(null)

const recommendedCount = computed(() => previewCases.value.filter((c) => c.recommend_run).length)
const moduleCounts = computed(() => {
  const m = {}
  for (const c of previewCases.value) {
    m[c.module_name] = (m[c.module_name] || 0) + 1
  }
  return m
})

async function handleUploadCases({ file }) {
  uploading.value = true
  try {
    const fd = new FormData()
    fd.append('file', file)
    const res = await http.post(`/api/cases/upload-analyze?project_id=${props.projectId}&auto_ai_analyze=${autoAiAnalyze.value}`, fd)
    uploadRes.value = res.data
    previewCases.value = res.data.cases || []
    ElMessage.success(res.message)
    await nextTick()
    selectAiRecommended()
  } finally {
    uploading.value = false
  }
}

function onPreviewSelectionChange(rows) {
  selectedPreviewIds.value = rows.map((r) => r.id)
}

function selectAiRecommended() {
  if (!previewTableRef.value) return
  previewTableRef.value.clearSelection()
  previewCases.value.forEach((row) => {
    if (row.recommend_run) previewTableRef.value.toggleRowSelection(row, true)
  })
}

function selectAllPreview() {
  if (!previewTableRef.value) return
  previewTableRef.value.clearSelection()
  previewCases.value.forEach((row) => previewTableRef.value.toggleRowSelection(row, true))
}

function clearPreviewSelection() {
  previewTableRef.value?.clearSelection()
}

function selectByModule(mod) {
  if (!previewTableRef.value) return
  previewCases.value.forEach((row) => {
    if (row.module_name === mod) previewTableRef.value.toggleRowSelection(row, true)
  })
}

async function runSelectedPreviewCases() {
  await http.post('/api/runs/start', {
    project_id: props.projectId,
    case_ids: selectedPreviewIds.value,
    slow_mo_ms: 200,
    cooldown_sec: 0.5,
    headless: true,
    healing_enabled: true,
    auto_reset_mall: true,
    preflight_check: true
  })
  ElMessage.success(`已提交 ${selectedPreviewIds.value.length} 条用例进入串行执行队列`)
  router.push('/execution')
}

async function doProbeDom() {
  probing.value = true
  try {
    const extras = extraUrlsText.value.split('\n').map((s) => s.trim()).filter(Boolean)
    const res = await http.post('/api/ai/probe-dom', {
      project_id: props.projectId,
      extra_urls: extras,
      scan_mall_modals: true
    })
    domResult.value = res.data
    ElMessage.success(res.message)
  } finally {
    probing.value = false
  }
}

async function doGenerate() {
  if (!genForm.requirement.trim()) {
    ElMessage.warning('请先输入测试需求描述')
    return
  }
  generating.value = true
  try {
    const extras = extraUrlsText.value.split('\n').map((s) => s.trim()).filter(Boolean)
    const res = await http.post('/api/ai/generate', {
      project_id: props.projectId,
      title: genForm.title,
      module_name: genForm.module_name,
      requirement: genForm.requirement,
      extra_urls: extras,
      dom_elements: domResult.value?.elements || null
    })
    generatedCase.value = res.data.case
    ElMessage.success(res.message)
  } finally {
    generating.value = false
  }
}

async function saveEditedScript() {
  if (!generatedCase.value) return
  const res = await http.put(`/api/cases/${generatedCase.value.id}`, {
    script_code: generatedCase.value.script_code,
    change_note: '工作台手工微调保存'
  })
  generatedCase.value = res.data
  ElMessage.success('已保存脚本并归档新版本快照')
}

function downloadStandalone(caseId) {
  downloadWithAuth(`/api/cases/${caseId}/standalone-script`, `test_case_${caseId}.py`)
}

async function runSingleCase(caseId) {
  await http.post('/api/runs/start', {
    project_id: props.projectId,
    case_ids: [caseId],
    slow_mo_ms: 200,
    headless: true,
    healing_enabled: true,
    auto_reset_mall: true
  })
  router.push('/execution')
}

function downloadCaseTemplate(fmt) {
  downloadWithAuth(`/api/cases/template?fmt=${fmt}`, `测试用例模板.${fmt}`)
}

function exportProjectCases(fmt) {
  downloadWithAuth(`/api/cases/export?project_id=${props.projectId}&fmt=${fmt}`, `测试用例导出.${fmt}`)
}
</script>

<style scoped>
.analysis-banner {
  padding: 12px 14px;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  background: var(--bg-subtle);
  margin-bottom: 14px;
}

.mod-chip {
  height: 24px;
  padding: 0 8px;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-sm);
  background: var(--bg-surface);
  color: var(--text-primary);
  font-size: 12px;
  cursor: pointer;
}

.mod-chip:hover {
  background: var(--accent-bg);
  color: var(--accent-fg);
  border-color: var(--accent-bg);
}
</style>

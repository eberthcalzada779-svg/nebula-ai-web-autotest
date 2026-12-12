<template>
  <div>
    <div class="page-header">
      <div>
        <h2 class="page-title">模型接入与高可靠限流看门狗配置</h2>
        <p class="page-sub">统一 OpenAI 兼容协议（API Key 全程脱敏存储与展示），内置防 429 串行限流退避与断网平滑降级</p>
      </div>
      <el-button type="primary" @click="openLlmDialog()">
        <el-icon style="margin-right: 4px"><Plus /></el-icon>新增兼容模型
      </el-button>
    </div>

    <div class="page-card">
      <div class="section-bar">
        <h3 class="section-title">大模型接入配置列表</h3>
        <span style="font-size: 12px; color: var(--text-muted)">填入您的国内云端 API Key 并激活即可切换为真机大模型推理</span>
      </div>
      <el-table :data="llms" border>
        <el-table-column prop="name" label="配置名称" min-width="200" />
        <el-table-column label="接入协议" width="130">
          <template #default="{ row }">
            <span class="status-pill mono">{{ row.provider_mode === 'mock_offline' ? 'OFFLINE' : 'OPENAI' }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="model_name" label="模型标识" width="160">
          <template #default="{ row }"><span class="mono">{{ row.model_name }}</span></template>
        </el-table-column>
        <el-table-column prop="base_url" label="Base URL" min-width="220" show-overflow-tooltip>
          <template #default="{ row }"><span class="mono" style="font-size: 12px">{{ row.base_url }}</span></template>
        </el-table-column>
        <el-table-column label="API Key (脱敏)" width="205">
          <template #default="{ row }">
            <code style="font-size: 12px; white-space: nowrap">{{ row.has_api_key ? row.api_key_masked : '未配置' }}</code>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="95">
          <template #default="{ row }">
            <span v-if="row.is_active" class="status-pill pass"><span class="dot"></span>激活中</span>
            <span v-else class="status-pill">备用</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="235" fixed="right">
          <template #default="{ row }">
            <el-button size="small" link type="primary" @click="openLlmDialog(row)">配置 Key</el-button>
            <el-button size="small" link type="primary" @click="testLlm(row)">连通测试</el-button>
            <el-button v-if="!row.is_active" size="small" plain @click="activateLlm(row)">激活</el-button>
            <el-button v-else size="small" plain disabled>已激活</el-button>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <div class="page-card">
      <div class="section-bar">
        <h3 class="section-title">防 429 限流节流与单条硬超时看门狗参数</h3>
      </div>
      <el-form label-width="230px" style="max-width: 700px">
        <el-form-item label="大模型最小串行调用间隔（秒）">
          <el-input-number v-model="sysForm.llm_min_interval_sec" :min="0" :max="30" :step="0.5" />
          <span style="margin-left: 12px; font-size: 12px; color: var(--text-muted)">防止高频批量请求触发 429 限流</span>
        </el-form-item>
        <el-form-item label="429 / 超时最大指数退避次数">
          <el-input-number v-model="sysForm.llm_max_retries" :min="1" :max="5" />
          <span style="margin-left: 12px; font-size: 12px; color: var(--text-muted)">按 2s → 4s → 8s 自动退避重试</span>
        </el-form-item>
        <el-form-item label="限流或断网时平滑降级离线兜底">
          <el-switch v-model="sysForm.llm_auto_fallback_offline" />
          <span style="margin-left: 12px; font-size: 12px; color: var(--text-muted)">保障离线演示或额度耗尽时任务不中断</span>
        </el-form-item>
        <el-form-item label="单条用例硬超时看门狗（秒）">
          <el-input-number v-model="sysForm.single_case_timeout_sec" :min="30" :max="600" :step="10" />
          <span style="margin-left: 12px; font-size: 12px; color: var(--text-muted)">超时自动熔断并强清孤儿浏览器进程树</span>
        </el-form-item>
        <el-form-item>
          <el-button type="primary" @click="saveSysSettings">保存高可靠运行参数</el-button>
        </el-form-item>
      </el-form>
    </div>

    <el-dialog v-model="llmDialogVisible" :title="editingLlmId ? '编辑大模型配置' : '新增大模型配置'" width="540px">
      <el-form :model="llmForm" label-width="110px">
        <el-form-item label="配置名称"><el-input v-model="llmForm.name" /></el-form-item>
        <el-form-item label="接入模式">
          <el-select v-model="llmForm.provider_mode" style="width: 100%">
            <el-option label="OpenAI 兼容协议（DeepSeek / 通义 / 智谱 / Ollama）" value="openai_compat" />
            <el-option label="内置离线智能演示引擎" value="mock_offline" />
          </el-select>
        </el-form-item>
        <el-form-item label="Base URL"><el-input v-model="llmForm.base_url" placeholder="https://api.deepseek.com/v1" /></el-form-item>
        <el-form-item label="模型名称"><el-input v-model="llmForm.model_name" placeholder="deepseek-chat / qwen-plus" /></el-form-item>
        <el-form-item label="API Key">
          <el-input v-model="llmForm.api_key" type="password" show-password placeholder="留空表示保持原有密钥不变（不回传明文）" />
        </el-form-item>
        <el-form-item label="立即设为激活"><el-switch v-model="llmForm.is_active" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="llmDialogVisible = false">取消</el-button>
        <el-button type="primary" @click="saveLlm">保存配置</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, onMounted } from 'vue'
import { ElMessage } from 'element-plus'
import http from '../api/http'

const llms = ref([])
const sysForm = reactive({
  llm_min_interval_sec: 2.0,
  llm_max_retries: 3,
  llm_auto_fallback_offline: true,
  single_case_timeout_sec: 120
})

const llmDialogVisible = ref(false)
const editingLlmId = ref(null)
const llmForm = reactive({ name: '', provider_mode: 'openai_compat', base_url: '', model_name: '', api_key: '', is_active: false })

async function loadAll() {
  const [lRes, sRes] = await Promise.all([http.get('/api/llm-configs'), http.get('/api/settings')])
  llms.value = lRes.data || []
  const s = sRes.data || {}
  sysForm.llm_min_interval_sec = Number(s.llm_min_interval_sec?.value ?? 2.0)
  sysForm.llm_max_retries = Number(s.llm_max_retries?.value ?? 3)
  sysForm.llm_auto_fallback_offline = String(s.llm_auto_fallback_offline?.value ?? 'true') === 'true'
  sysForm.single_case_timeout_sec = Number(s.single_case_timeout_sec?.value ?? 120)
}

function openLlmDialog(row = null) {
  editingLlmId.value = row ? row.id : null
  Object.assign(
    llmForm,
    row
      ? { name: row.name, provider_mode: row.provider_mode, base_url: row.base_url, model_name: row.model_name, api_key: '', is_active: row.is_active }
      : { name: '', provider_mode: 'openai_compat', base_url: '', model_name: '', api_key: '', is_active: true }
  )
  llmDialogVisible.value = true
}

async function saveLlm() {
  const payload = { ...llmForm }
  if (!payload.api_key) delete payload.api_key
  if (editingLlmId.value) {
    await http.put(`/api/llm-configs/${editingLlmId.value}`, payload)
  } else {
    await http.post('/api/llm-configs', payload)
  }
  ElMessage.success('大模型配置已保存')
  llmDialogVisible.value = false
  loadAll()
}

async function activateLlm(row) {
  const res = await http.post(`/api/llm-configs/${row.id}/activate`)
  ElMessage.success(res.message)
  loadAll()
}

async function testLlm(row) {
  ElMessage.info(`正在测试 ${row.name} 连通性...`)
  const res = await http.post(`/api/llm-configs/${row.id}/test`)
  ElMessage.success(res.message)
}

async function saveSysSettings() {
  const res = await http.put('/api/settings', {
    settings: {
      llm_min_interval_sec: sysForm.llm_min_interval_sec,
      llm_max_retries: sysForm.llm_max_retries,
      llm_auto_fallback_offline: sysForm.llm_auto_fallback_offline ? 'true' : 'false',
      single_case_timeout_sec: sysForm.single_case_timeout_sec
    }
  })
  ElMessage.success(res.message)
}

onMounted(loadAll)
</script>

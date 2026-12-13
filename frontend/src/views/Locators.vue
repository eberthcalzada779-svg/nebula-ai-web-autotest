<template>
  <div>
    <div class="page-header">
      <div>
        <h2 class="page-title">自定义定位元素库</h2>
        <p class="page-sub">上传整合的 JSON / YAML / CSV / Excel 定位文档（原文件 100% 只读归档），AI 生成脚本时优先复用并以实时 DOM 兜底</p>
      </div>
      <div style="display: flex; gap: 8px; flex-wrap: wrap">
        <el-button plain @click="downloadTemplate('xlsx')">Excel 模板</el-button>
        <el-button plain @click="downloadTemplate('json')">JSON 模板</el-button>
        <el-button plain @click="exportRevision">导出修订建议副本</el-button>
        <el-button type="primary" @click="openEdit()">
          <el-icon style="margin-right: 4px"><Plus /></el-icon>新增定位条目
        </el-button>
      </div>
    </div>

    <div class="page-card">
      <div class="toolbar-strip" style="margin-bottom: 0">
        <el-upload :show-file-list="false" :http-request="handleUpload" accept=".json,.yaml,.yml,.csv,.xlsx,.xls">
          <el-button type="primary">
            <el-icon style="margin-right: 4px"><Upload /></el-icon>上传定位元素文档
          </el-button>
        </el-upload>
        <span style="font-size: 12.5px; color: var(--text-secondary)">
          只读保护规则：上传原件按 SHA-256 只读归档永不篡改；存在错误行时自动放行合法条目并输出精确行号报错清单。
        </span>
      </div>

      <div v-if="uploadReport" style="margin-top: 14px">
        <div style="display: flex; gap: 8px; flex-wrap: wrap; align-items: center">
          <span class="status-pill"><span class="dot"></span>文件：{{ uploadReport.original_filename }}</span>
          <span class="status-pill pass"><span class="dot"></span>合法入库：{{ uploadReport.valid_rows }}</span>
          <span class="status-pill" :class="uploadReport.invalid_rows ? 'fail' : ''">
            <span class="dot"></span>异常错误行：{{ uploadReport.invalid_rows }}
          </span>
        </div>

        <el-table v-if="uploadReport.validation_errors?.length" :data="uploadReport.validation_errors" size="small" border style="margin-top: 10px">
          <el-table-column prop="row_no" label="出错行号" width="90">
            <template #default="{ row }"><span class="mono">L{{ row.row_no }}</span></template>
          </el-table-column>
          <el-table-column prop="element_name" label="元素名称" width="160" />
          <el-table-column label="报错原因（请自行修改原文档）">
            <template #default="{ row }">
              <span style="color: var(--status-fail)">{{ row.errors.join('；') }}</span>
            </template>
          </el-table-column>
        </el-table>
      </div>
    </div>

    <div class="page-card">
      <div class="section-bar">
        <h3 class="section-title">项目定位元素清单（{{ locators.length }}）</h3>
        <div style="display: flex; gap: 8px; flex-wrap: wrap; align-items: center">
          <el-input v-model="keyword" placeholder="搜索页面 / 元素名 / 表达式..." size="small" style="width: 220px" clearable @input="loadLocators" />
          <el-button size="small" plain @click="loadLocators">刷新</el-button>
          <el-button
            size="small"
            type="danger"
            plain
            :disabled="selectedIds.length === 0 || deleting"
            :loading="deleting"
            @click="batchRemoveSelected"
          >
            批量删除所选 ({{ selectedIds.length }})
          </el-button>
          <el-button
            size="small"
            type="danger"
            plain
            :disabled="locators.length === 0 || deleting"
            @click="clearAllLocators"
          >
            清空全部元素
          </el-button>
        </div>
      </div>

      <el-table ref="tableRef" :data="locators" :row-key="(r) => r.id" border @selection-change="onSelectionChange">
        <el-table-column type="selection" width="44" />
        <el-table-column prop="page_name" label="所属页面" width="125" show-overflow-tooltip />
        <el-table-column prop="element_name" label="元素名称" width="150" show-overflow-tooltip />
        <el-table-column prop="locator_type" label="方式" width="84">
          <template #default="{ row }"><span class="status-pill mono">{{ row.locator_type }}</span></template>
        </el-table-column>
        <el-table-column prop="locator_value" label="定位表达式" min-width="210">
          <template #default="{ row }"><code style="font-size: 12.5px">{{ row.locator_value }}</code></template>
        </el-table-column>
        <el-table-column prop="description" label="用途说明" min-width="160" show-overflow-tooltip />
        <el-table-column prop="source_file" label="来源文档" width="140" show-overflow-tooltip />
        <el-table-column label="操作" width="110" fixed="right">
          <template #default="{ row }">
            <el-button size="small" link type="primary" @click="openEdit(row)">编辑</el-button>
            <el-button size="small" link type="danger" @click="removeItem(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <el-dialog v-model="dialogVisible" :title="editingId ? '编辑定位元素' : '新增定位元素'" width="500px">
      <el-form :model="form" label-width="100px">
        <el-form-item label="所属页面"><el-input v-model="form.page_name" /></el-form-item>
        <el-form-item label="页面路径"><el-input v-model="form.page_url_pattern" /></el-form-item>
        <el-form-item label="元素名称"><el-input v-model="form.element_name" /></el-form-item>
        <el-form-item label="定位方式">
          <el-select v-model="form.locator_type" style="width: 100%">
            <el-option v-for="t in ['testid', 'role', 'label', 'placeholder', 'text', 'css', 'xpath']" :key="t" :label="t" :value="t" />
          </el-select>
        </el-form-item>
        <el-form-item label="定位表达式"><el-input v-model="form.locator_value" /></el-form-item>
        <el-form-item label="用途说明"><el-input v-model="form.description" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" @click="saveItem">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, watch, onMounted } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import http, { downloadWithAuth } from '../api/http'

const props = defineProps({ projectId: Number })
const tableRef = ref(null)
const locators = ref([])
const selectedIds = ref([])
const deleting = ref(false)
const keyword = ref('')
const uploadReport = ref(null)
const dialogVisible = ref(false)
const editingId = ref(null)
const form = reactive({ page_name: '默认页面', page_url_pattern: '/', element_name: '', locator_type: 'testid', locator_value: '', description: '' })

function onSelectionChange(rows) {
  selectedIds.value = (rows || []).map((r) => r.id)
}

async function loadLocators() {
  if (!props.projectId) return
  const res = await http.get('/api/locators', { params: { project_id: props.projectId, keyword: keyword.value } })
  locators.value = res.data || []
  selectedIds.value = []
}

async function handleUpload({ file }) {
  const fd = new FormData()
  fd.append('file', file)
  const res = await http.post(`/api/locators/upload?project_id=${props.projectId}`, fd)
  uploadReport.value = res.data
  ElMessage.success(res.message)
  loadLocators()
}

function downloadTemplate(fmt) {
  downloadWithAuth(`/api/locators/template?fmt=${fmt}`, `定位元素模板.${fmt}`)
}

function exportRevision() {
  downloadWithAuth(`/api/locators/export-revision?project_id=${props.projectId}&fmt=xlsx`, '定位元素_修订建议副本.xlsx')
}

function openEdit(row = null) {
  editingId.value = row ? row.id : null
  Object.assign(
    form,
    row
      ? { page_name: row.page_name, page_url_pattern: row.page_url_pattern, element_name: row.element_name, locator_type: row.locator_type, locator_value: row.locator_value, description: row.description }
      : { page_name: '默认页面', page_url_pattern: '/', element_name: '', locator_type: 'testid', locator_value: '', description: '' }
  )
  dialogVisible.value = true
}

async function saveItem() {
  const payload = { ...form, project_id: props.projectId }
  if (editingId.value) {
    await http.put(`/api/locators/${editingId.value}`, payload)
  } else {
    await http.post('/api/locators', payload)
  }
  ElMessage.success('保存成功')
  dialogVisible.value = false
  loadLocators()
}

async function removeItem(row) {
  try {
    await ElMessageBox.confirm(
      `确定删除定位元素「${row.element_name}」吗？仅删除平台库内条目，原始上传文档保持 100% 只读不变。`,
      '确认删除',
      { confirmButtonText: '确认删除', cancelButtonText: '取消', type: 'warning' }
    )
  } catch {
    return
  }
  await http.delete(`/api/locators/${row.id}`)
  ElMessage.success('已删除')
  loadLocators()
}

async function batchRemoveSelected() {
  if (!selectedIds.value.length) return
  try {
    await ElMessageBox.confirm(
      `确定批量删除已勾选的 ${selectedIds.value.length} 条定位元素吗？仅删除平台库内条目，原始上传文档保持 100% 只读不变。`,
      '确认批量删除',
      { confirmButtonText: '确认批量删除', cancelButtonText: '取消', type: 'warning' }
    )
  } catch {
    return
  }
  deleting.value = true
  try {
    const res = await http.post('/api/locators/batch-delete', { locator_ids: selectedIds.value })
    ElMessage.success(res.message || `已批量删除 ${selectedIds.value.length} 条定位元素`)
    tableRef.value?.clearSelection()
    await loadLocators()
  } finally {
    deleting.value = false
  }
}

async function clearAllLocators() {
  if (!props.projectId || !locators.value.length) return
  try {
    await ElMessageBox.confirm(
      `确定清空当前项目的全部库内定位元素吗？清空后您可以重新导入最新定位文档；原始上传归档文件仍保持 100% 只读不变。`,
      '确认清空本项目定位元素',
      { confirmButtonText: '确认清空', cancelButtonText: '取消', type: 'warning' }
    )
  } catch {
    return
  }
  deleting.value = true
  try {
    const res = await http.delete('/api/locators/clear', { params: { project_id: props.projectId } })
    ElMessage.success(res.message || '已清空当前项目定位元素')
    tableRef.value?.clearSelection()
    await loadLocators()
  } finally {
    deleting.value = false
  }
}

watch(
  () => props.projectId,
  () => {
    selectedIds.value = []
    loadLocators()
  }
)

onMounted(loadLocators)
</script>

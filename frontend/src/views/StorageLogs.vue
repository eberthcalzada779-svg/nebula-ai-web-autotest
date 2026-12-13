<template>
  <div>
    <div class="page-header">
      <div>
        <h2 class="page-title">测试日志与 8 大目录强一致存储清理</h2>
        <p class="page-sub">实时透明呈现各产物目录磁盘占用；清理后表格即时刷新且同步联动 Allure 报告中心与执行记录入口</p>
      </div>
      <div style="display: flex; gap: 8px">
        <el-button plain @click="loadAll">刷新磁盘统计</el-button>
        <el-button type="danger" plain @click="cleanCategory('all_temp', '全部临时运行产物（不含只读上传原件）')">
          清空全部临时产物
        </el-button>
      </div>
    </div>

    <div class="page-card">
      <div class="section-bar">
        <div>
          <h3 class="section-title">8 大受控产物目录磁盘占用表</h3>
          <p class="page-sub mono">TOTAL {{ summary.total_human }} ｜ FILES {{ summary.total_files }}</p>
        </div>
      </div>

      <el-table :data="summary.directories" border>
        <el-table-column prop="name" label="产物类别" width="190" />
        <el-table-column prop="relative_path" label="物理路径" width="210">
          <template #default="{ row }"><code style="font-size: 12px">{{ row.relative_path }}</code></template>
        </el-table-column>
        <el-table-column prop="description" label="用途与强一致联动说明" min-width="260" />
        <el-table-column prop="file_count" label="文件数" width="85" align="center">
          <template #default="{ row }"><span class="mono">{{ row.file_count }}</span></template>
        </el-table-column>
        <el-table-column prop="size_human" label="磁盘占用" width="110" align="right">
          <template #default="{ row }"><strong class="mono">{{ row.size_human }}</strong></template>
        </el-table-column>
        <el-table-column label="操作" width="115" align="center" fixed="right">
          <template #default="{ row }">
            <el-button size="small" type="danger" plain :disabled="row.file_count === 0" @click="cleanCategory(row.key, row.name)">
              清空目录
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <div class="page-card">
      <div class="section-bar">
        <div>
          <h3 class="section-title">测试运行日志中心（自动滚动淘汰）</h3>
          <p class="page-sub">超出上限时仅删除最旧 `.log` 物理文件，绝不误删 Allure 报告与历史统计数据</p>
        </div>
        <div style="display: flex; align-items: center; gap: 8px">
          <span style="font-size: 12.5px; color: var(--text-secondary)">最高保留条数 (5~1000)：</span>
          <el-input-number v-model="maxLogRetention" :min="5" :max="1000" size="small" style="width: 112px" />
          <el-button type="primary" size="small" @click="saveLogLimit">保存并立即生效</el-button>
        </div>
      </div>

      <el-table :data="logs" border>
        <el-table-column prop="run_code" label="运行编号" width="195">
          <template #default="{ row }"><span class="mono" style="font-size: 12px">{{ row.run_code }}</span></template>
        </el-table-column>
        <el-table-column prop="case_title" label="测试用例标题" min-width="200" show-overflow-tooltip />
        <el-table-column prop="file_size_human" label="大小" width="95">
          <template #default="{ row }"><span class="mono">{{ row.file_size_human }}</span></template>
        </el-table-column>
        <el-table-column label="物理状态" width="140">
          <template #default="{ row }">
            <span class="status-pill" :class="row.file_exists ? 'pass' : ''">
              <span class="dot"></span>
              {{ row.file_exists ? '有效可下载' : (row.cleanup_reason === 'auto_rotated' ? '已超限淘汰' : '已手动清理') }}
            </span>
          </template>
        </el-table-column>
        <el-table-column prop="created_at" label="生成时间" width="160">
          <template #default="{ row }"><span class="mono" style="font-size: 12px">{{ row.created_at }}</span></template>
        </el-table-column>
        <el-table-column label="操作" width="190" fixed="right">
          <template #default="{ row }">
            <template v-if="row.file_exists">
              <el-button size="small" link type="primary" @click="viewLog(row)">查看</el-button>
              <el-button size="small" link type="primary" @click="downloadLog(row)">下载 .log</el-button>
              <el-button size="small" link type="danger" @click="cleanOneLog(row)">删除</el-button>
            </template>
            <span v-else style="font-size: 12px; color: var(--text-muted)">物理文件已移除</span>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <el-dialog v-model="viewVisible" :title="`详细运行日志 — ${viewingCode}`" width="76%">
      <pre class="code-viewer">{{ viewingContent }}</pre>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import http, { downloadWithAuth } from '../api/http'

const summary = ref({ total_human: '0 B', total_files: 0, directories: [] })
const logs = ref([])
const maxLogRetention = ref(300)
const viewVisible = ref(false)
const viewingCode = ref('')
const viewingContent = ref('')

async function loadAll() {
  const [sRes, lRes, cfgRes] = await Promise.all([
    http.get('/api/storage/summary'),
    http.get('/api/logs'),
    http.get('/api/settings')
  ])
  summary.value = sRes.data
  logs.value = lRes.data || []
  maxLogRetention.value = Number(cfgRes.data?.max_log_retention?.value || 300)
}

async function cleanCategory(key, label) {
  await ElMessageBox.confirm(`确认清空【${label}】？清理后磁盘空间表将立即刷新，关联 Allure 报告亦同步消失。`, '强一致清理确认', { type: 'warning' })
  const res = await http.post('/api/storage/clean', { category: key })
  summary.value = res.data.summary
  ElMessage.success(res.message)
  loadAll()
}

async function saveLogLimit() {
  const res = await http.put('/api/settings', { settings: { max_log_retention: maxLogRetention.value } })
  ElMessage.success(res.message)
  loadAll()
}

async function viewLog(row) {
  const res = await http.get(`/api/runs/${row.test_run_id}/log/content`)
  viewingCode.value = row.run_code
  viewingContent.value = res.data.content
  viewVisible.value = true
}

function downloadLog(row) {
  downloadWithAuth(`/api/runs/${row.test_run_id}/log/download`, `测试日志_${row.run_code}.log`)
}

async function cleanOneLog(row) {
  await http.post(`/api/storage/clean-run/${row.test_run_id}?target=log`)
  ElMessage.success('日志文件已物理删除')
  loadAll()
}

onMounted(loadAll)
</script>

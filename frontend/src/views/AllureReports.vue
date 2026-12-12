<template>
  <div>
    <div class="page-header">
      <div>
        <h2 class="page-title">Allure 测试报告中心</h2>
        <p class="page-sub">物理磁盘强一致核验：仅显示真实存在的报告（清理中心删除后同步移除）；支持内嵌浏览与单文件离线 HTML 下载</p>
      </div>
      <el-button plain @click="loadReports">
        <el-icon style="margin-right: 4px"><Refresh /></el-icon>刷新列表
      </el-button>
    </div>

    <el-row :gutter="16">
      <el-col :xs="24" :lg="8">
        <div class="page-card" style="min-height: 600px">
          <div class="section-bar">
            <h3 class="section-title">现存报告列表（{{ reports.length }}）</h3>
          </div>
          <el-empty v-if="!reports.length" description="当前无磁盘现存 Allure 报告（尚未运行或已被清理）" />
          <div
            v-for="rep in reports"
            :key="rep.report_name"
            class="rep-item"
            :class="{ active: activeReport?.report_name === rep.report_name }"
            @click="activeReport = rep"
          >
            <div style="display: flex; justify-content: space-between; align-items: center; gap: 6px">
              <strong class="mono" style="font-size: 12px">{{ rep.report_name }}</strong>
              <span class="status-pill" :class="rep.is_suite_report ? 'run' : 'pass'">
                {{ rep.is_suite_report ? '套件总报告' : '单条报告' }}
              </span>
            </div>
            <div style="font-size: 13px; color: var(--text-primary); margin: 6px 0 4px">{{ rep.case_title }}</div>
            <div class="mono" style="font-size: 11px; color: var(--text-secondary); margin-bottom: 4px">
              有效执行率 {{ rep.effective_exec_rate_percent ?? 100 }}% · 通过 {{ rep.passed_count ?? 0 }} / 失败 {{ rep.failed_count ?? 0 }} / 拦截 {{ rep.blocked_count ?? 0 }}
            </div>
            <div class="mono" style="font-size: 11.5px; color: var(--text-muted)">{{ rep.executed_at }}</div>
            <div style="margin-top: 8px; display: flex; gap: 8px; flex-wrap: wrap">
              <el-button size="small" plain @click.stop="downloadOffline(rep)">下载离线单文件 HTML</el-button>
              <el-button size="small" type="danger" link @click.stop="cleanThisReport(rep)">清理报告</el-button>
            </div>
          </div>
        </div>
      </el-col>

      <el-col :xs="24" :lg="16">
        <div class="page-card" style="padding: 12px; min-height: 600px">
          <div v-if="activeReport" class="section-bar" style="padding: 0 4px">
            <strong style="font-size: 13.5px">{{ activeReport.case_title }}</strong>
            <el-button size="small" plain @click="openNewTab(activeReport.allure_url)">新标签全屏打开</el-button>
          </div>
          <iframe
            v-if="activeReport"
            :key="activeReport.allure_url"
            :src="activeReport.allure_url"
            style="width: 100%; height: 560px; border: 1px solid var(--border-color); border-radius: 6px; background: #fff"
          ></iframe>
          <el-empty v-else description="从左侧选择一份 Allure 报告进行内嵌审阅" />
        </div>
      </el-col>
    </el-row>
  </div>
</template>

<script setup>
import { ref, watch, onMounted } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import http, { downloadWithAuth } from '../api/http'

const props = defineProps({ projectId: Number })
const reports = ref([])
const activeReport = ref(null)

async function loadReports() {
  const res = await http.get('/api/reports/allure', { params: { project_id: props.projectId || undefined } })
  reports.value = res.data || []
  if (reports.value.length) {
    if (!activeReport.value || !reports.value.some((r) => r.report_name === activeReport.value.report_name)) {
      activeReport.value = reports.value[0]
    }
  } else {
    activeReport.value = null
  }
}

function downloadOffline(rep) {
  ElMessage.info('正在按需生成可断网双击的 --single-file 离线 Allure HTML...')
  downloadWithAuth(`/api/reports/allure/${rep.run_id}/offline`, `Allure离线报告_${rep.report_name}.html`)
}

async function cleanThisReport(rep) {
  await ElMessageBox.confirm(`清理后 ${rep.report_name} 的磁盘文件将被物理删除，并立即从报告中心消失，是否确认？`, '强一致清理确认', { type: 'warning' })
  await http.post(`/api/storage/clean-run/${rep.run_id}?target=allure`)
  ElMessage.success('Allure 报告已物理删除并同步移除')
  loadReports()
}

function openNewTab(url) {
  window.open(url, '_blank')
}

watch(() => props.projectId, loadReports)

onMounted(loadReports)
</script>

<style scoped>
.rep-item {
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  padding: 12px;
  margin-bottom: 10px;
  cursor: pointer;
  background: var(--bg-canvas);
  transition: border-color 0.12s, background-color 0.12s;
}
.rep-item:hover {
  border-color: var(--border-strong);
}
.rep-item.active {
  border-color: var(--text-primary);
  background: var(--bg-subtle);
}
</style>

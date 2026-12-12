<template>
  <div>
    <div class="page-header">
      <div>
        <h2 class="page-title">效率总览与实验定量对比看板</h2>
        <p class="page-sub">汇总自动化用例覆盖、脚本生成效率提升倍率、V1→V2 定位自愈率及五维错误归因分布</p>
      </div>
      <div style="display: flex; gap: 8px">
        <el-button size="default" plain @click="loadStats">
          <el-icon style="margin-right: 4px"><Refresh /></el-icon>刷新数据
        </el-button>
        <el-button size="default" type="primary" @click="exportCsv">
          <el-icon style="margin-right: 4px"><Download /></el-icon>导出论文实验 CSV
        </el-button>
      </div>
    </div>

    <div class="kpi-grid">
      <div class="kpi-card">
        <div class="kpi-label">测试用例资产</div>
        <div class="kpi-value">{{ stats.case_count }}</div>
        <div class="kpi-meta">当前项目结构化用例总数</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">自定义定位库</div>
        <div class="kpi-value">{{ stats.locator_count }}</div>
        <div class="kpi-meta">AI 优先复用元素条目</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">有效执行率</div>
        <div class="kpi-value">{{ stats.effective_exec_rate_percent }}%</div>
        <div class="kpi-meta mono">有效 {{ stats.effective_run_count || 0 }} / 拦截 {{ stats.blocked_count || 0 }}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">有效执行通过率</div>
        <div class="kpi-value" style="color: var(--status-pass)">{{ stats.pass_rate_percent }}%</div>
        <div class="kpi-meta">剔除环境拦截与取消态</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">V1→V2 定位自愈率</div>
        <div class="kpi-value">{{ stats.healing_rate_percent }}%</div>
        <div class="kpi-meta mono">成功 {{ stats.healing_success || 0 }} / 总触发 {{ stats.healing_total || 0 }}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">脚本生成提速</div>
        <div class="kpi-value">{{ stats.efficiency_compare?.speedup_ratio || 0 }}x</div>
        <div class="kpi-meta mono">AI {{ stats.efficiency_compare?.ai_avg_sec || 0 }}s vs 手工 480s</div>
      </div>
    </div>

    <el-row :gutter="16">
      <el-col :xs="24" :md="12">
        <div class="page-card">
          <div class="section-bar">
            <h3 class="section-title">手工脚本编写 vs AI 辅助双产出平均耗时（秒）</h3>
            <span class="mono" style="font-size: 12px; color: var(--text-muted)">LOWER IS BETTER</span>
          </div>
          <div ref="barChartRef" style="height: 320px"></div>
        </div>
      </el-col>
      <el-col :xs="24" :md="12">
        <div class="page-card">
          <div class="section-bar">
            <h3 class="section-title">执行终态与五维错误归因分布</h3>
            <span class="mono" style="font-size: 12px; color: var(--text-muted)">RUNS = {{ stats.run_count || 0 }}</span>
          </div>
          <div ref="pieChartRef" style="height: 320px"></div>
        </div>
      </el-col>
    </el-row>
  </div>
</template>

<script setup>
import { ref, watch, onMounted, onBeforeUnmount, nextTick } from 'vue'
import * as echarts from 'echarts'
import http, { downloadWithAuth } from '../api/http'
import { useTheme } from '../composables/useTheme'

const props = defineProps({ projectId: Number })
const { isDarkTheme } = useTheme()

const stats = ref({
  case_count: 0,
  locator_count: 0,
  run_count: 0,
  blocked_count: 0,
  cancelled_count: 0,
  effective_run_count: 0,
  pass_rate_percent: 0,
  effective_exec_rate_percent: 0,
  healing_total: 0,
  healing_success: 0,
  healing_rate_percent: 0,
  efficiency_compare: { manual_avg_sec: 480, ai_avg_sec: 3.5, speedup_ratio: 137 },
  category_distribution: {}
})

const barChartRef = ref(null)
const pieChartRef = ref(null)
let barChart = null
let pieChart = null

async function loadStats() {
  const res = await http.get('/api/dashboard/stats', { params: { project_id: props.projectId || undefined } })
  stats.value = res.data
  await nextTick()
  renderCharts()
}

function renderCharts() {
  const dark = isDarkTheme.value
  const textColor = dark ? '#a1a1aa' : '#52525b'
  const strongText = dark ? '#fafafa' : '#09090b'
  const gridLine = dark ? '#27272a' : '#e4e4e7'
  const tooltipBg = dark ? '#18181b' : '#ffffff'

  if (barChartRef.value) {
    if (!barChart) barChart = echarts.init(barChartRef.value)
    barChart.setOption({
      backgroundColor: 'transparent',
      tooltip: {
        trigger: 'axis',
        backgroundColor: tooltipBg,
        borderColor: gridLine,
        textStyle: { color: strongText }
      },
      grid: { left: 52, right: 20, top: 30, bottom: 36 },
      xAxis: {
        type: 'category',
        data: ['传统手工 Selenium 编写', '本平台 AI 辅助双产出'],
        axisLine: { lineStyle: { color: gridLine } },
        axisLabel: { color: textColor, fontSize: 12 }
      },
      yAxis: {
        type: 'value',
        name: '秒 (s)',
        nameTextStyle: { color: textColor },
        splitLine: { lineStyle: { color: gridLine, type: 'dashed' } },
        axisLabel: { color: textColor }
      },
      series: [
        {
          type: 'bar',
          barWidth: 46,
          data: [
            { value: stats.value.efficiency_compare?.manual_avg_sec || 480, itemStyle: { color: dark ? '#3f3f46' : '#a1a1aa', borderRadius: [4, 4, 0, 0] } },
            { value: stats.value.efficiency_compare?.ai_avg_sec || 3.5, itemStyle: { color: strongText, borderRadius: [4, 4, 0, 0] } }
          ],
          label: { show: true, position: 'top', formatter: '{c} s', color: strongText, fontFamily: 'Consolas, monospace' }
        }
      ]
    })
  }

  if (pieChartRef.value) {
    if (!pieChart) pieChart = echarts.init(pieChartRef.value)
    const dist = stats.value.category_distribution || {}
    const colorMap = {
      '正常通过': dark ? '#4ade80' : '#15803d',
      'AI自愈代为通过': dark ? '#fbbf24' : '#d97706',
      '环境拦截(blocked)': dark ? '#c084fc' : '#7e22ce',
      '定位文档错误': dark ? '#a1a1aa' : '#52525b',
      '用例编写错误': dark ? '#71717a' : '#71717a',
      '网站真实Bug': dark ? '#f87171' : '#b91c1c',
      '环境与网络异常': dark ? '#60a5fa' : '#2563eb'
    }
    const pieData = Object.entries(dist)
      .filter(([, v]) => v > 0)
      .map(([name, value]) => ({ name, value, itemStyle: { color: colorMap[name] || strongText } }))

    pieChart.setOption({
      backgroundColor: 'transparent',
      tooltip: {
        trigger: 'item',
        backgroundColor: tooltipBg,
        borderColor: gridLine,
        textStyle: { color: strongText }
      },
      legend: { bottom: 0, textStyle: { color: textColor, fontSize: 12 } },
      series: [
        {
          type: 'pie',
          radius: ['46%', '70%'],
          itemStyle: { borderColor: dark ? '#111113' : '#ffffff', borderWidth: 2 },
          label: { color: textColor, fontSize: 12 },
          data: pieData.length ? pieData : [{ name: '暂无执行记录', value: 1, itemStyle: { color: gridLine } }]
        }
      ]
    })
  }
}

watch(isDarkTheme, () => {
  renderCharts()
})

watch(() => props.projectId, () => {
  loadStats()
})

function exportCsv() {
  downloadWithAuth('/api/dashboard/export-experiment-csv', '论文第五章_实验对比数据.csv')
}

function handleResize() {
  barChart?.resize()
  pieChart?.resize()
}

onMounted(() => {
  loadStats()
  window.addEventListener('resize', handleResize)
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', handleResize)
  barChart?.dispose()
  pieChart?.dispose()
})
</script>

<template>
  <div>
    <div class="page-header">
      <div>
        <h2 class="page-title">被测项目管理与靶场环境控制</h2>
        <p class="page-sub">配置任意外部站点运行参数与登录态 storage_state 复用，并实时切换内置星云演示商城版本与可控缺陷</p>
      </div>
      <el-button type="primary" @click="openDialog()">
        <el-icon style="margin-right: 4px"><Plus /></el-icon>新建测试项目
      </el-button>
    </div>

    <!-- 内置演示商城靶场沙盒控制台 -->
    <div class="page-card">
      <div class="section-bar">
        <div>
          <h3 class="section-title">
            <span class="status-pill pass"><span class="dot"></span>本地靶场</span>
            星云演示商城沙盒控制台
          </h3>
          <p class="page-sub">完整覆盖 11 个商城核心功能模块；切换至 V2 改版可演示 AI 定位自愈，勾选缺陷开关可验证五维错误归因</p>
        </div>
        <div style="display: flex; gap: 8px">
          <el-button size="small" plain @click="openMall">打开演示商城</el-button>
          <el-button size="small" type="danger" plain @click="resetMall">重置沙盒数据</el-button>
        </div>
      </div>

      <div class="toolbar-strip" style="margin-bottom: 0">
        <div style="display: flex; align-items: center; gap: 8px">
          <span style="font-size: 12.5px; font-weight: 600">界面版本：</span>
          <el-radio-group v-model="mallCfg.ui_version" size="small" @change="saveMallConfig">
            <el-radio-button value="v1">V1 标准版</el-radio-button>
            <el-radio-button value="v2">V2 改版（触发自愈）</el-radio-button>
          </el-radio-group>
        </div>
        <el-divider direction="vertical" />
        <el-checkbox v-model="mallCfg.bug_coupon_no_discount" @change="saveMallConfig">缺陷 1：优惠券核销未减价</el-checkbox>
        <el-checkbox v-model="mallCfg.bug_empty_password_login" @change="saveMallConfig">缺陷 2：空密码可直接登录</el-checkbox>
        <el-checkbox v-model="mallCfg.bug_negative_cart_qty" @change="saveMallConfig">缺陷 3：购物车允许负数量</el-checkbox>
      </div>
    </div>

    <!-- 项目资产表 -->
    <div class="page-card">
      <div class="section-bar">
        <h3 class="section-title">已纳管测试项目列表（{{ projects.length }}）</h3>
      </div>
      <el-table :data="projects" border>
        <el-table-column prop="name" label="项目名称" min-width="210" />
        <el-table-column prop="base_url" label="被测根地址 (Base URL)" min-width="230" show-overflow-tooltip>
          <template #default="{ row }"><span class="mono">{{ row.base_url }}</span></template>
        </el-table-column>
        <el-table-column label="视口 / 超时" width="150">
          <template #default="{ row }">
            <span class="mono">{{ row.viewport_width }}×{{ row.viewport_height }} · {{ row.timeout_sec }}s</span>
          </template>
        </el-table-column>
        <el-table-column label="外部登录态 (storage_state)" width="320">
          <template #default="{ row }">
            <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
              <span
                class="status-pill"
                :class="
                  row.storage_state_status === 'expired' || row.storage_state_status === 'empty' || row.storage_state_status === 'invalid_json'
                    ? 'fail'
                    : row.storage_state_status === 'expiring_soon'
                      ? 'warn'
                      : row.has_storage_state
                        ? 'pass'
                        : ''
                "
              >
                <span class="dot"></span>
                {{
                  row.storage_state_status === 'expired'
                    ? '登录态已过期'
                    : row.storage_state_status === 'expiring_soon'
                      ? '即将过期'
                      : row.storage_state_status === 'empty' || row.storage_state_status === 'invalid_json'
                        ? '登录态异常'
                        : row.has_storage_state
                          ? '已绑定免登'
                          : '未绑定'
                }}
              </span>
              <el-button size="small" link type="primary" @click="captureState(row)">捕获登录态</el-button>
              <el-button size="small" link @click="checkSession(row)">校验会话</el-button>
              <el-button v-if="row.has_storage_state" size="small" link type="danger" @click="clearState(row)">清除</el-button>
            </div>
            <div
              v-if="row.has_storage_state && row.storage_state_summary"
              class="mono"
              :style="{
                fontSize: '11px',
                marginTop: '2px',
                color:
                  row.storage_state_status === 'expired'
                    ? 'var(--status-fail)'
                    : row.storage_state_status === 'expiring_soon'
                      ? 'var(--status-warn)'
                      : 'var(--text-muted)'
              }"
            >
              {{ row.storage_state_summary }}
            </div>
            <div v-if="row.health_check_path" class="mono" style="font-size: 11px; color: var(--text-muted); margin-top: 2px">
              兜底预检入口: {{ row.health_check_path }}
            </div>
            <div class="mono" style="font-size: 11px; margin-top: 2px" :style="{ color: row.has_test_account ? 'var(--text-secondary)' : 'var(--text-muted)' }">
              通用测试账号: {{ row.has_test_account ? `${row.test_account_user} (${row.test_account_password_masked || '***'})` : '未配置' }}
            </div>
          </template>
        </el-table-column>
        <el-table-column label="用例 / 定位" width="130">
          <template #default="{ row }"><span class="mono">{{ row.case_count }} / {{ row.locator_count }}</span></template>
        </el-table-column>
        <el-table-column label="操作" width="130" fixed="right">
          <template #default="{ row }">
            <el-button size="small" link type="primary" @click="openDialog(row)">编辑</el-button>
            <el-button size="small" link type="danger" @click="removeProject(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <el-dialog v-model="dialogVisible" :title="editingId ? '编辑测试项目' : '新建测试项目'" width="520px">
      <el-form :model="form" label-width="110px">
        <el-form-item label="项目名称"><el-input v-model="form.name" placeholder="例如：业务系统回归测试" /></el-form-item>
        <el-form-item label="目标网址"><el-input v-model="form.base_url" placeholder="https://example.com/" /></el-form-item>
        <el-form-item label="会话校验入口">
          <el-input v-model="form.health_check_path" placeholder="选填，如 /user/index.html（仅用于批次兜底预检，门禁优先采用例关联 URL）" />
        </el-form-item>
        <el-form-item label="通用测试账号">
          <el-input v-model="form.test_account_user" placeholder="选填，用于未登录/退出重登等独立匿名用例环境变量注入" />
        </el-form-item>
        <el-form-item label="通用测试密码">
          <el-input
            v-model="form.test_account_password"
            type="password"
            show-password
            :disabled="form.clear_test_account"
            :placeholder="editingHasTestAccount ? '已脱敏保存（***），留空不改；输入新密码则覆盖' : '选填，脱敏保存，严禁明文写入日志与导出脚本'"
          />
          <div
            v-if="editingId && editingHasTestAccount"
            style="display: flex; align-items: center; justify-content: space-between; width: 100%; margin-top: 4px"
          >
            <span class="mono" style="font-size: 11px; color: var(--text-muted)">当前已配置密码（已脱敏，留空则保留原密码）</span>
            <el-checkbox v-model="form.clear_test_account">清除已配置测试账号</el-checkbox>
          </div>
        </el-form-item>
        <el-form-item label="默认超时(秒)"><el-input-number v-model="form.timeout_sec" :min="5" :max="180" /></el-form-item>
        <el-form-item label="视口分辨率">
          <el-input-number v-model="form.viewport_width" :min="360" :max="2560" />
          <span style="margin: 0 8px">×</span>
          <el-input-number v-model="form.viewport_height" :min="480" :max="1600" />
        </el-form-item>
        <el-form-item label="项目说明"><el-input v-model="form.description" type="textarea" rows="3" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" @click="saveProject">保存配置</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, onMounted, inject } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import http from '../api/http'

const reloadTopProjects = inject('reloadProjects', () => {})
const projects = ref([])
const mallCfg = reactive({
  ui_version: 'v1',
  bug_coupon_no_discount: false,
  bug_empty_password_login: false,
  bug_negative_cart_qty: false
})

const dialogVisible = ref(false)
const editingId = ref(null)
const editingHasTestAccount = ref(false)
const form = reactive({
  name: '',
  base_url: '',
  health_check_path: '',
  test_account_user: '',
  test_account_password: '',
  clear_test_account: false,
  timeout_sec: 30,
  viewport_width: 1280,
  viewport_height: 720,
  description: ''
})

async function loadAll() {
  const [pRes, mRes] = await Promise.all([http.get('/api/projects'), http.get('/api/mall/sandbox/config')])
  projects.value = pRes.data || []
  Object.assign(mallCfg, mRes.data || {})
}

async function saveMallConfig() {
  await http.post('/api/mall/sandbox/config', mallCfg)
  ElMessage.success('靶场沙盒配置已生效')
}

async function resetMall() {
  await http.post('/api/mall/sandbox/reset', { keep_config: true })
  ElMessage.success('演示商城业务数据已恢复初始状态')
}

function openMall() {
  window.open('/mall/', '_blank')
}

function openDialog(row = null) {
  editingId.value = row ? row.id : null
  editingHasTestAccount.value = Boolean(row?.has_test_account)
  Object.assign(
    form,
    row
      ? {
          name: row.name,
          base_url: row.base_url,
          health_check_path: row.health_check_path || '',
          test_account_user: row.test_account_user || '',
          test_account_password: '',
          clear_test_account: false,
          timeout_sec: row.timeout_sec,
          viewport_width: row.viewport_width,
          viewport_height: row.viewport_height,
          description: row.description
        }
      : {
          name: '',
          base_url: '',
          health_check_path: '',
          test_account_user: '',
          test_account_password: '',
          clear_test_account: false,
          timeout_sec: 30,
          viewport_width: 1280,
          viewport_height: 720,
          description: ''
        }
  )
  dialogVisible.value = true
}

async function saveProject() {
  if (editingId.value) {
    await http.put(`/api/projects/${editingId.value}`, form)
    ElMessage.success('项目配置已更新')
  } else {
    await http.post('/api/projects', form)
    ElMessage.success('测试项目创建成功')
  }
  dialogVisible.value = false
  await loadAll()
  reloadTopProjects()
}

async function removeProject(row) {
  await ElMessageBox.confirm(`确认删除项目“${row.name}”及其下属用例与记录？`, '高危确认', { type: 'warning' })
  await http.delete(`/api/projects/${row.id}`)
  ElMessage.success('项目已删除')
  await loadAll()
  reloadTopProjects()
}

async function captureState(row) {
  ElMessage.info('正在弹出浏览器，请在完成目标网站登录后关闭窗口以自动保存登录态')
  await http.post(`/api/projects/${row.id}/storage-state/capture`)
  ElMessage.success('外部登录态 storage_state.json 已绑定')
  loadAll()
}

async function checkSession(row) {
  ElMessage.info(`正在检测 ${row.name} 的会话与安全验证门禁...`)
  const res = await http.post(`/api/projects/${row.id}/storage-state/check`)
  if (res.data?.ok) {
    ElMessage.success(`会话有效：${res.data.final_url}（${res.data.title || '页面正常'}）`)
  } else {
    ElMessage.warning(res.data?.reason || '会话校验未通过，请重新捕获登录态')
  }
}

async function clearState(row) {
  await http.delete(`/api/projects/${row.id}/storage-state`)
  ElMessage.success('已清除登录态文件')
  loadAll()
}

onMounted(loadAll)
</script>

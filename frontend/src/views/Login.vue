<template>
  <div class="auth-layout">
    <!-- 左栏：严肃工程能力与架构声明 -->
    <section class="auth-aside">
      <div class="aside-top">
        <div class="aside-brand">
          <span class="aside-mark mono">QA</span>
          <div>
            <div class="aside-title">智测星云 · AI 自动化测试工程台</div>
            <div class="aside-ver mono">BUILD v3.4 · PLAYWRIGHT + PYTEST + ALLURE</div>
          </div>
        </div>
      </div>

      <div class="aside-body">
        <h1>面向工程验证的<br />AI 辅助 Web 自动化测试平台</h1>
        <p class="aside-desc">
          聚焦高精度 DOM 语义精简、用户自定义定位优先融合、受控 AST 安全沙箱执行、失败自愈透明留痕与双版本离线 Allure 报告闭环。
        </p>

        <div class="spec-list">
          <div class="spec-item">
            <span class="spec-idx mono">01</span>
            <div>
              <div class="spec-name">原始上传文档 100% 只读保护</div>
              <div class="spec-sub">支持用例体检、部分容错报错定位与第三方大模型测试策略推荐</div>
            </div>
          </div>
          <div class="spec-item">
            <span class="spec-idx mono">02</span>
            <div>
              <div class="spec-name">高可靠执行看门狗与断点续跑</div>
              <div class="spec-sub">优雅停止、硬超时进程树回收、防 429 串行退避限流与三档速度控制</div>
            </div>
          </div>
          <div class="spec-item">
            <span class="spec-idx mono">03</span>
            <div>
              <div class="spec-name">强一致存储清理与离线独立交付</div>
              <div class="spec-sub">单文件离线 Allure HTML、零依赖独立 .py 脚本与 7 类反馈 ZIP 打包</div>
            </div>
          </div>
        </div>
      </div>

      <div class="aside-foot mono">
        JWT STATELESS AUTH · ISOLATED BROWSER CONTEXT · LOCAL SANDBOX READY
      </div>
    </section>

    <!-- 右栏：极简认证区 + 顶部主题三态切换 -->
    <section class="auth-main">
      <div class="auth-topbar">
        <div class="theme-switcher" role="group" aria-label="主题切换">
          <button class="theme-btn" :class="{ active: themeMode === 'light' }" @click="setThemeMode('light')">
            <el-icon><Sunny /></el-icon><span>浅色</span>
          </button>
          <button class="theme-btn" :class="{ active: themeMode === 'dark' }" @click="setThemeMode('dark')">
            <el-icon><Moon /></el-icon><span>深色</span>
          </button>
          <button class="theme-btn" :class="{ active: themeMode === 'system' }" @click="setThemeMode('system')">
            <el-icon><Monitor /></el-icon><span>跟随系统</span>
          </button>
        </div>
      </div>

      <div class="auth-form-wrap">
        <div class="form-head">
          <h2>身份认证</h2>
          <p>输入测试工程师凭证以进入自动化测试控制台</p>
        </div>

        <el-form :model="form" label-position="top" @submit.prevent="onSubmit">
          <el-form-item label="账号">
            <el-input v-model="form.username" placeholder="请输入用户名" size="large" />
          </el-form-item>
          <el-form-item label="密码">
            <el-input
              v-model="form.password"
              type="password"
              show-password
              placeholder="请输入密码"
              size="large"
              @keyup.enter="onSubmit"
            />
          </el-form-item>

          <el-button type="primary" size="large" :loading="loading" style="width: 100%; margin-top: 4px" @click="onSubmit">
            登录控制台
          </el-button>
          <el-button size="default" plain style="width: 100%; margin-top: 10px; margin-left: 0" @click="fillDemo">
            填入演示账号（admin / 123456）
          </el-button>
        </el-form>

        <div class="auth-note">
          平台采用独立 Bearer JWT 令牌，与内置演示商城靶场会话完全隔离。
        </div>
      </div>
    </section>
  </div>
</template>

<script setup>
import { reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import http, { setAuthSession } from '../api/http'
import { useTheme } from '../composables/useTheme'

const router = useRouter()
const { themeMode, setThemeMode } = useTheme()
const loading = ref(false)
const form = reactive({ username: '', password: '' })

function fillDemo() {
  form.username = 'admin'
  form.password = '123456'
  ElMessage.info('已填入演示凭证，点击“登录控制台”进入系统')
}

async function onSubmit() {
  if (!form.username || !form.password) {
    ElMessage.warning('请输入账号与密码')
    return
  }
  loading.value = true
  try {
    const res = await http.post('/api/auth/login', form)
    setAuthSession(res.data.token, res.data.user)
    ElMessage.success('认证通过，已进入测试工程台')
    router.push('/dashboard')
  } finally {
    loading.value = false
  }
}
</script>

<style scoped>
.auth-layout {
  min-height: 100vh;
  display: grid;
  grid-template-columns: 1.15fr 1fr;
  background: var(--bg-canvas);
}

@media (max-width: 900px) {
  .auth-layout {
    grid-template-columns: 1fr;
  }
  .auth-aside {
    display: none !important;
  }
}

.auth-aside {
  background: var(--bg-surface);
  border-right: 1px solid var(--border-color);
  padding: 32px 44px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
}

.aside-brand {
  display: flex;
  align-items: center;
  gap: 12px;
}

.aside-mark {
  width: 34px;
  height: 34px;
  border-radius: 6px;
  background: var(--accent-bg);
  color: var(--accent-fg);
  display: flex;
  align-items: center;
  justify-content: center;
  font-weight: 700;
  font-size: 13px;
}

.aside-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
}

.aside-ver {
  font-size: 11px;
  color: var(--text-muted);
  margin-top: 2px;
}

.aside-body h1 {
  margin: 0;
  font-size: 28px;
  line-height: 1.3;
  letter-spacing: -0.02em;
  color: var(--text-primary);
}

.aside-desc {
  margin: 14px 0 28px;
  font-size: 13.5px;
  line-height: 1.65;
  color: var(--text-secondary);
  max-width: 480px;
}

.spec-list {
  display: flex;
  flex-direction: column;
  gap: 16px;
  max-width: 480px;
}

.spec-item {
  display: flex;
  gap: 12px;
  padding: 12px 14px;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  background: var(--bg-canvas);
}

.spec-idx {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-muted);
  padding-top: 2px;
}

.spec-name {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--text-primary);
}

.spec-sub {
  font-size: 12px;
  color: var(--text-muted);
  margin-top: 3px;
}

.aside-foot {
  font-size: 11px;
  color: var(--text-muted);
  letter-spacing: 0.03em;
}

.auth-main {
  display: flex;
  flex-direction: column;
  padding: 24px 36px;
}

.auth-topbar {
  display: flex;
  justify-content: flex-end;
}

.theme-switcher {
  display: inline-flex;
  background: var(--bg-subtle);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  padding: 2px;
  gap: 2px;
}

.theme-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 26px;
  padding: 0 9px;
  border: none;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-secondary);
  font-size: 12px;
  cursor: pointer;
}

.theme-btn.active {
  background: var(--bg-surface);
  color: var(--text-primary);
  font-weight: 600;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.08);
}

.auth-form-wrap {
  width: 100%;
  max-width: 380px;
  margin: auto;
  background: var(--bg-surface);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-lg);
  padding: 28px 28px 24px;
}

.form-head {
  margin-bottom: 22px;
}

.form-head h2 {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  color: var(--text-primary);
}

.form-head p {
  margin: 6px 0 0;
  font-size: 12.5px;
  color: var(--text-muted);
}

.auth-note {
  margin-top: 18px;
  padding-top: 14px;
  border-top: 1px solid var(--border-color);
  font-size: 12px;
  color: var(--text-muted);
  line-height: 1.5;
}
</style>

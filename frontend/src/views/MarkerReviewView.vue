<template>
  <section class="page review-page" data-module="marker_review">
    <header class="page-head">
      <div>
        <h2>批量核对界桩</h2>
        <p class="page-desc">
          堤上桩清理后成组交办复查：一次交办多处点位，回执逐条对应桩号；缺照片的桩留待补测，
          已确认的回执保留拍摄坐标与当时路线版次。
        </p>
      </div>
      <div class="page-actions">
        <span v-if="!onlineStatus" class="offline-badge" data-testid="offline-indicator">离线模式</span>
        <button v-if="!onlineStatus && offlineQueueCount" class="btn" data-testid="sync-now" type="button" @click="triggerSync">
          同步离线数据({{ offlineQueueCount }})
        </button>
        <button class="btn" data-testid="reload" type="button" @click="reload">刷新</button>
      </div>
    </header>

    <p v-if="errorMessage" class="error-text" role="alert" data-testid="error">{{ errorMessage }}</p>
    <p v-if="notice" class="notice-text" role="status" data-testid="notice">{{ notice }}</p>

    <div class="review-grid">
      <aside class="review-side">
        <div class="panel">
          <h3>核对批次</h3>
          <p v-if="!batches.length" class="empty-state">还没有成组交办的核对批次</p>
          <button
            v-for="batch in batches"
            :key="batch.id"
            class="batch-item"
            :class="{ active: batch.id === selectedBatchId }"
            type="button"
            :data-testid="`batch-${batch.id}`"
            @click="selectBatch(batch.id)"
          >
            <strong>{{ batch.批次编号 }}</strong>
            <span>{{ batch.巡护路线 }} · {{ batch.桩号清单 }}</span>
            <span class="batch-meta">{{ batch.status }} · {{ batch.核对进度 || '未开始' }}</span>
          </button>
        </div>

        <form class="panel" data-testid="create-batch-form" @submit.prevent="submitBatch">
          <h3>成组交办</h3>
          <label class="create-field">
            <span>巡护路线</span>
            <select v-model.number="draft.route_id" data-testid="batch-route">
              <option v-for="route in routes" :key="route.id" :value="route.id">
                {{ route.路线名称 }}（{{ route.生效版本 }}）
              </option>
            </select>
          </label>
          <div class="field-row">
            <label class="create-field">
              <span>路线版次</span>
              <input v-model="draft.route_version" data-testid="batch-version" placeholder="如 v1.2" />
            </label>
            <label class="create-field">
              <span>负责人</span>
              <input v-model="draft.operator" data-testid="batch-operator" placeholder="交办人" />
            </label>
          </div>
          <div
            v-for="(point, index) in draft.points"
            :key="index"
            class="point-row"
            :data-testid="`point-${index}`"
          >
            <div class="field-row">
              <label class="create-field">
                <span>桩号</span>
                <input v-model="point.桩号" :data-testid="`point-stake-${index}`" placeholder="11" />
              </label>
              <label class="create-field">
                <span>拍摄位置</span>
                <input v-model="point.拍摄位置" :data-testid="`point-place-${index}`" placeholder="防浪墙" />
              </label>
            </div>
            <div class="field-row">
              <label class="create-field">
                <span>拍摄坐标</span>
                <input v-model="point.拍摄坐标" :data-testid="`point-coord-${index}`" placeholder="N32°39'02&quot; E117°19'11&quot;" />
              </label>
              <label class="create-field">
                <span>定位照片</span>
                <input v-model="point.定位照片" :data-testid="`point-photo-${index}`" placeholder="照片编号" />
              </label>
            </div>
            <button
              v-if="draft.points.length > 1"
              class="link"
              type="button"
              @click="draft.points.splice(index, 1)"
            >
              移除该点位
            </button>
          </div>
          <div class="page-actions">
            <button class="btn ghost" type="button" data-testid="add-point" @click="addPoint">再加一处</button>
            <button class="btn primary" type="submit" data-testid="submit-batch" :disabled="creating">
              {{ creating ? '交办中…' : '交办核对' }}
            </button>
          </div>
        </form>
      </aside>

      <div class="review-main">
        <div v-if="detail" class="panel">
          <div class="panel-head">
            <h3>本次核对 · {{ detail.entry.批次编号 }}</h3>
            <span class="tag" :data-testid="'batch-status'">{{ detail.entry.status }} · {{ detail.entry.核对进度 }}</span>
          </div>
          <p class="panel-note">
            路线：{{ detail.entry.巡护路线 }} · 交办版次 {{ detail.entry.路线版次 }} ·
            {{ detail.entry.交办时间 }}
            <span v-if="detail.entry.派发任务单"> · 已派发 {{ detail.entry.派发任务单 }}</span>
          </p>

          <div class="table-scroll"><table class="data-table">
            <thead>
              <tr>
                <th>桩号</th><th>界桩编号</th><th>应交位置</th><th>状态</th>
                <th>核对结果</th><th>拍摄坐标</th><th>路线版次</th><th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="check in detail.items"
                :key="check.id"
                :data-testid="`check-${check.桩号}`"
                :data-status="check.status"
              >
                <td>{{ check.桩号 }}</td>
                <td>{{ check.界桩编号 }}</td>
                <td>{{ check.应交位置 || '—' }}</td>
                <td>{{ check.status }}</td>
                <td>{{ check.核对结果 || '—' }}</td>
                <td>{{ check.拍摄坐标 || '—' }}</td>
                <td>{{ check.路线版次 }}</td>
                <td class="row-actions">
                  <button
                    class="link"
                    type="button"
                    :data-testid="`submit-${check.桩号}`"
                    @click="openCheck(check)"
                  >
                    {{ check.status === '已确认' ? '重发回执' : '提交回执' }}
                  </button>
                  <button
                    class="link"
                    type="button"
                    :data-testid="`change-${check.桩号}`"
                    @click="openChange(check)"
                  >
                    线路更正
                  </button>
                </td>
              </tr>
            </tbody>
          </table></div>

          <p v-if="detail.invalid_coordinates.length" class="error-text" data-testid="invalid-coordinates">
            坐标仍无效：{{ detail.invalid_coordinates.map((row) => row.桩号).join('、') }}
          </p>
          <p v-if="detail.missing_stakes.length" class="panel-note" data-testid="missing-stakes">
            仍缺现场核对：{{ detail.missing_stakes.map((row) => `${row.桩号}（${row.缺项}）`).join('、') }}
          </p>
        </div>

        <div v-if="calibration" class="panel" data-testid="calibration">
          <div class="panel-head">
            <h3>片区校核</h3>
            <span class="tag" :class="{ ok: calibration.ready_for_redispatch }">
              {{ calibration.ready_for_redispatch ? '可以重新派发' : '仍有桩缺现场核对' }}
            </span>
          </div>
          <div class="review-grid inner">
            <div>
              <h4>已凭回执确认（{{ calibration.verified.length }}）</h4>
              <ul class="plain-list">
                <li v-for="receipt in calibration.verified" :key="receipt.回执编号" :data-testid="`verified-${receipt.桩号}`">
                  {{ receipt.桩号 }} 桩 · {{ receipt.拍摄位置 }} · {{ receipt.拍摄坐标 }}
                  <small>回执 {{ receipt.回执编号 }} / {{ receipt.状态 }}</small>
                </li>
              </ul>
            </div>
            <div>
              <h4>仍缺现场核对（{{ calibration.missing_markers.length }}）</h4>
              <ul class="plain-list">
                <li v-for="marker in calibration.missing_markers" :key="marker.界桩编号" :data-testid="`missing-${marker.桩号}`">
                  {{ marker.桩号 }} 桩 · {{ marker.设置位置 || '位置待定' }} · {{ marker.缺项 }}
                </li>
                <li v-if="!calibration.missing_markers.length">无</li>
              </ul>
            </div>
          </div>
          <p v-if="calibration.invalid_coordinates.length" class="error-text" data-testid="calibration-invalid">
            坐标无效：{{ calibration.invalid_coordinates.map((row) => `${row.桩号}（${row.原因}）`).join('、') }}
          </p>
          <p class="panel-note">
            最近派发：
            <template v-if="calibration.latest_dispatch">
              {{ calibration.latest_dispatch.任务单 }} · 依据 {{ calibration.latest_dispatch.依据回执 || '—' }}
            </template>
            <template v-else>还没有凭核对回执派发的任务单</template>
          </p>
          <div class="page-actions">
            <button
              class="btn primary"
              type="button"
              data-testid="redispatch"
              :disabled="!calibration.ready_for_redispatch || redispatching"
              @click="dispatchNext"
            >
              {{ redispatching ? '派发中…' : '凭回执派发下一班' }}
            </button>
          </div>
        </div>
      </div>
    </div>

    <div v-if="checkForm" class="modal-backdrop" data-testid="check-modal">
      <form class="modal" @submit.prevent="saveCheck">
        <h3>第 {{ checkForm.桩号 }} 桩核对回执</h3>
        <p class="panel-note">已确认的回执再次到达时返回原条目，拍摄坐标和路线版次不会被覆盖。</p>
        <label class="create-field">
          <span>拍摄位置</span>
          <input v-model="checkForm.拍摄位置" data-testid="check-place" placeholder="如 防浪墙" />
        </label>
        <div class="field-row">
          <label class="create-field">
            <span>拍摄坐标</span>
            <input v-model="checkForm.拍摄坐标" data-testid="check-coord" placeholder="N32°39'02&quot; E117°19'11&quot;" />
          </label>
          <label class="create-field">
            <span>定位照片</span>
            <input v-model="checkForm.定位照片" data-testid="check-photo" placeholder="照片编号" />
          </label>
        </div>
        <div class="field-row">
          <label class="create-field">
            <span>现场实测</span>
            <input v-model="checkForm.现场实测" data-testid="check-measure" placeholder="桩体状况" />
          </label>
          <label class="create-field">
            <span>客户端回执号</span>
            <input v-model="checkForm.客户端回执号" data-testid="check-ref" placeholder="重发时用于去重" />
          </label>
        </div>
        <div class="page-actions">
          <button class="btn" type="button" @click="checkForm = null">取消</button>
          <button class="btn primary" type="submit" data-testid="save-check" :disabled="saving">
            {{ saving ? '提交中…' : '提交回执' }}
          </button>
        </div>
      </form>
    </div>

    <div v-if="changeForm" class="modal-backdrop" data-testid="change-modal">
      <form class="modal" @submit.prevent="saveChange">
        <h3>第 {{ changeForm.桩号 }} 桩线路更正</h3>
        <p class="panel-note">迟到的更正只改未确认的桩；已确认回执保留原位置、原坐标和原版次。</p>
        <div class="field-row">
          <label class="create-field">
            <span>更正后位置</span>
            <input v-model="changeForm.new_position" data-testid="change-position" placeholder="如 闸北" required />
          </label>
          <label class="create-field">
            <span>新路线版次</span>
            <input v-model="changeForm.route_version" data-testid="change-version" placeholder="如 v1.3" />
          </label>
        </div>
        <label class="create-field">
          <span>负责人收到时间（可晚于交办时间）</span>
          <input v-model="changeForm.requested_at" data-testid="change-requested-at" placeholder="2026-11-30 08:00:00" />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="changeForm = null">取消</button>
          <button class="btn primary" type="submit" data-testid="save-change" :disabled="saving">
            {{ saving ? '登记中…' : '登记更正' }}
          </button>
        </div>
      </form>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'

import { fetchJson } from '@/api/client'
import {
  createBatch,
  getBatch,
  getCalibration,
  listBatches,
  redispatch,
  requestRouteChange,
  submitCheck,
} from '@/api/marker-review'
import type { BatchDetail, Calibration, CheckSubmission, ReviewBatch, ReviewCheck } from '@/api/marker-review'
import { enqueueOffline, getOfflineQueue, isOnline, syncOfflineQueue } from '@/utils/offline-queue'

type RouteOption = { id: number; 路线名称: string; 生效版本: string; 负责人: string }
type DraftPoint = Required<Pick<CheckSubmission, '桩号' | '拍摄位置' | '拍摄坐标' | '定位照片' | '现场实测'>>

const routes = ref<RouteOption[]>([])
const batches = ref<ReviewBatch[]>([])
const selectedBatchId = ref<number | null>(null)
const detail = ref<BatchDetail | null>(null)
const calibration = ref<Calibration | null>(null)

const errorMessage = ref('')
const notice = ref('')
const creating = ref(false)
const saving = ref(false)
const redispatching = ref(false)

const onlineStatus = ref(isOnline())
const offlineQueueCount = ref(0)

const draft = ref({
  route_id: 1,
  route_version: '',
  operator: '',
  points: [emptyPoint()],
})

const checkForm = ref<(CheckSubmission & { 桩号: string; checkId: number }) | null>(null)
const changeForm = ref<{ 桩号: string; new_position: string; route_version: string; requested_at: string } | null>(null)

function emptyPoint(): DraftPoint {
  return { 桩号: '', 拍摄位置: '', 拍摄坐标: '', 定位照片: '', 现场实测: '' }
}

function addPoint() {
  draft.value.points.push(emptyPoint())
}

function setError(error: unknown, fallback: string) {
  const message = error instanceof Error ? error.message : fallback
  errorMessage.value = message
}

async function loadRoutes() {
  const payload = await fetchJson<{ items: RouteOption[] }>('/api/patrol_route?size=200')
  routes.value = payload.items
  const current = routes.value.find((route) => route.id === draft.value.route_id)
  if (!current && routes.value.length) draft.value.route_id = routes.value[0].id
  if (current && !draft.value.route_version) draft.value.route_version = current.生效版本
}

async function reload() {
  errorMessage.value = ''
  try {
    batches.value = await listBatches()
    if (selectedBatchId.value === null && batches.value.length) {
      selectedBatchId.value = batches.value[0].id
    }
    if (selectedBatchId.value !== null) {
      await selectBatch(selectedBatchId.value)
    } else {
      detail.value = null
      calibration.value = null
    }
  } catch (error) {
    setError(error, '核对批次读取失败')
  }
}

async function selectBatch(batchId: number) {
  selectedBatchId.value = batchId
  try {
    detail.value = await getBatch(batchId)
    const routeId = Number(detail.value.entry.路线id)
    calibration.value = routeId ? await getCalibration(routeId) : null
  } catch (error) {
    setError(error, '核对详情读取失败')
  }
}

async function submitBatch() {
  errorMessage.value = ''
  notice.value = ''
  const points = draft.value.points.filter((point) => point.桩号.trim())
  if (!points.length) {
    errorMessage.value = '至少填一个桩号'
    return
  }
  creating.value = true
  try {
    if (!onlineStatus.value) {
      enqueueOffline({
        module: 'marker_batch',
        routeId: draft.value.route_id,
        values: {
          路线id: String(draft.value.route_id),
          路线版次: draft.value.route_version,
          负责人: draft.value.operator,
          客户端批次号: `device-${Date.now()}`,
          点位: JSON.stringify(points),
        },
      })
      offlineQueueCount.value = getOfflineQueue().length
      notice.value = '已暂存至离线队列，复网后按同一批次交办'
      return
    }
    const result = await createBatch({
      route_id: draft.value.route_id,
      route_version: draft.value.route_version,
      operator: draft.value.operator,
      remark: '',
      points,
      client_batch_ref: `device-${Date.now()}`,
    })
    if (!result.ok) throw new Error(result.message)
    notice.value = result.message
    draft.value.points = [emptyPoint()]
    selectedBatchId.value = result.entry.id
    await reload()
  } catch (error) {
    setError(error, '交办核对失败')
  } finally {
    creating.value = false
  }
}

function openCheck(check: ReviewCheck) {
  notice.value = ''
  checkForm.value = {
    桩号: String(check.桩号),
    checkId: check.id,
    拍摄位置: String(check.拍摄位置 || ''),
    拍摄坐标: String(check.拍摄坐标 || ''),
    定位照片: String(check.定位照片 || ''),
    现场实测: String(check.现场实测 || ''),
    客户端回执号: '',
  }
}

async function saveCheck() {
  const form = checkForm.value
  if (!form || !detail.value) return
  saving.value = true
  errorMessage.value = ''
  try {
    if (!onlineStatus.value) {
      enqueueOffline({
        module: 'marker_check',
        routeId: Number(detail.value.entry.路线id),
        values: {
          核对批次: String(detail.value.entry.批次编号),
          桩号: form.桩号,
          拍摄位置: form.拍摄位置 ?? '',
          拍摄坐标: form.拍摄坐标 ?? '',
          定位照片: form.定位照片 ?? '',
          现场实测: form.现场实测 ?? '',
          客户端回执号: form.客户端回执号 || `recv-${Date.now()}`,
        },
      })
      offlineQueueCount.value = getOfflineQueue().length
      notice.value = `第 ${form.桩号} 桩回执已暂存，复网后自动回传`
      checkForm.value = null
      return
    }
    const result = await submitCheck(detail.value.entry.id, {
      桩号: form.桩号,
      拍摄位置: form.拍摄位置,
      拍摄坐标: form.拍摄坐标,
      定位照片: form.定位照片,
      现场实测: form.现场实测,
      客户端回执号: form.客户端回执号 || undefined,
    })
    if (!result.ok) throw new Error(result.message)
    notice.value = result.message
    checkForm.value = null
    await selectBatch(detail.value.entry.id)
    batches.value = await listBatches()
  } catch (error) {
    setError(error, '提交回执失败')
  } finally {
    saving.value = false
  }
}

function openChange(check: ReviewCheck) {
  notice.value = ''
  changeForm.value = {
    桩号: String(check.桩号),
    new_position: '',
    route_version: String(check.路线版次 || ''),
    requested_at: '',
  }
}

async function saveChange() {
  const form = changeForm.value
  if (!form || !detail.value) return
  saving.value = true
  errorMessage.value = ''
  try {
    if (!onlineStatus.value) {
      enqueueOffline({
        module: 'marker_route_change',
        routeId: Number(detail.value.entry.路线id),
        values: {
          桩号: form.桩号,
          新位置: form.new_position,
          新路线版次: form.route_version,
          申请时间: form.requested_at,
          负责人: detail.value.entry.负责人 || '',
        },
      })
      offlineQueueCount.value = getOfflineQueue().length
      notice.value = `第 ${form.桩号} 桩线路更正已暂存`
      changeForm.value = null
      return
    }
    const result = await requestRouteChange({
      桩号: form.桩号,
      new_position: form.new_position,
      route_id: Number(detail.value.entry.路线id),
      route_version: form.route_version,
      requested_at: form.requested_at || undefined,
      负责人: String(detail.value.entry.负责人 || ''),
      batch_id: detail.value.entry.id,
    })
    if (!result.ok) throw new Error(result.message)
    notice.value = result.message
    changeForm.value = null
    await selectBatch(detail.value.entry.id)
  } catch (error) {
    setError(error, '线路更正登记失败')
  } finally {
    saving.value = false
  }
}

async function dispatchNext() {
  if (!calibration.value || !detail.value) return
  redispatching.value = true
  errorMessage.value = ''
  try {
    const routeId = Number(detail.value.entry.路线id)
    const result = await redispatch(routeId, detail.value.entry.id)
    notice.value = result.message
    await selectBatch(detail.value.entry.id)
    batches.value = await listBatches()
  } catch (error) {
    setError(error, '重新派发失败')
  } finally {
    redispatching.value = false
  }
}

async function triggerSync() {
  errorMessage.value = ''
  try {
    const result = await syncOfflineQueue()
    offlineQueueCount.value = getOfflineQueue().length
    if (result.synced > 0) {
      notice.value = `同步完成：成功${result.synced}条`
      await reload()
    }
    if (result.failed > 0) {
      errorMessage.value = `同步完成：成功${result.synced}条，失败${result.failed}条`
    }
  } catch (error) {
    setError(error, '同步失败')
  }
}

let checkInterval: ReturnType<typeof setInterval> | null = null

onMounted(async () => {
  try {
    await loadRoutes()
  } catch (error) {
    setError(error, '巡护路线读取失败')
  }
  await reload()
  offlineQueueCount.value = getOfflineQueue().length
  checkInterval = setInterval(() => {
    onlineStatus.value = isOnline()
    offlineQueueCount.value = getOfflineQueue().length
  }, 3000)
})

onUnmounted(() => {
  if (checkInterval) {
    clearInterval(checkInterval)
    checkInterval = null
  }
})

const selectedBatch = computed(() =>
  batches.value.find((batch) => batch.id === selectedBatchId.value) ?? null,
)
</script>

<style scoped>
.review-grid { display: grid; grid-template-columns: minmax(280px, 360px) minmax(0, 1fr); gap: 16px; align-items: start; }
.review-grid.inner { grid-template-columns: 1fr 1fr; }
.review-side { display: flex; flex-direction: column; gap: 16px; }
.review-main { display: flex; flex-direction: column; gap: 16px; min-width: 0; }
.panel { background: #fff; border: 1px solid var(--border); border-radius: 10px; padding: 16px; }
.panel h3 { margin: 0 0 8px; font-size: 16px; }
.panel h4 { margin: 6px 0; font-size: 13px; color: var(--muted); }
.panel-head { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }
.panel-note { color: var(--muted); font-size: 12px; margin: 6px 0; }
.batch-item { display: flex; flex-direction: column; gap: 2px; width: 100%; text-align: left; background: none; border: 1px solid transparent; border-radius: 8px; padding: 8px; cursor: pointer; }
.batch-item:hover { background: #f2f5f0; }
.batch-item.active { border-color: var(--brand); background: #eef5ea; }
.batch-meta { color: var(--muted); font-size: 12px; }
.field-row { display: flex; gap: 10px; flex-wrap: wrap; }
.field-row .create-field { flex: 1 1 140px; }
.point-row { border-top: 1px dashed var(--border); padding-top: 8px; margin-top: 8px; }
.plain-list { list-style: none; margin: 0; padding: 0; font-size: 13px; }
.plain-list li { padding: 4px 0; border-bottom: 1px solid #f0f2f5; }
.plain-list small { display: block; color: var(--muted); }
.tag { background: #e6ede7; border-radius: 12px; padding: 2px 10px; font-size: 12px; }
.tag.ok { background: #dce9cc; color: #163e32; font-weight: 700; }
.notice-text { color: #175849; font-size: 13px; }
select { font: inherit; border: 1px solid #9eafa4; border-radius: 6px; padding: 8px; width: 100%; }
@media (max-width: 960px) {
  .review-grid, .review-grid.inner { grid-template-columns: 1fr; }
}
</style>

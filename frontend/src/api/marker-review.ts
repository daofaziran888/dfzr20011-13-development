/** 批量核对界桩：成组交办、逐条回执、迟到线路更正、片区校核与重新派发。 */
import { request } from './client'

export type ReviewBatch = {
  id: number
  status: string
  批次编号: string
  巡护路线: string
  路线id: number
  路线版次: string
  桩号清单: string
  点位数量: number
  交办时间: string
  核对进度: string
  派发任务单?: string
  派发回执?: string
  负责人?: string
  备注说明?: string
  [field: string]: string | number | boolean | undefined
}

export type ReviewCheck = {
  id: number
  status: string
  桩号: string
  界桩编号: string
  核对批次: string
  拍摄位置: string
  拍摄坐标: string
  现场实测: string
  定位照片: string
  核对结果: string
  坐标校验: string
  位置校验?: string
  应交位置: string
  路线版次: string
  回执时间: string
  登记编号: string
  [field: string]: string | number | boolean | undefined
}

export type MissingMarker = {
  桩号: string
  界桩编号: string
  设置位置?: string
  缺项: string
}

export type InvalidCoordinate = {
  桩号: string
  界桩编号: string
  拍摄坐标: string
  原因: string
}

export type BatchDetail = {
  ok: boolean
  message: string
  entry: ReviewBatch
  items: ReviewCheck[]
  invalid_coordinates: InvalidCoordinate[]
  missing_stakes: { 桩号: string; 界桩编号: string; 缺项: string }[]
}

export type Calibration = {
  route: Record<string, unknown>
  batch: ReviewBatch | null
  verified: { 回执编号: string; 桩号: string; 拍摄位置: string; 拍摄坐标: string; 状态: string }[]
  missing_markers: MissingMarker[]
  pending_resurvey: { 回执编号: string; 桩号: string; 核对结果: string }[]
  invalid_coordinates: InvalidCoordinate[]
  ready_for_redispatch: boolean
  receipt_ids: string[]
  latest_dispatch: { 任务单: string; 依据回执: string; 核对批次: string } | null
}

export type CheckSubmission = {
  桩号?: string
  拍摄位置?: string
  拍摄坐标?: string
  定位照片?: string
  现场实测?: string
  备注说明?: string
  客户端回执号?: string
}

async function json<T>(response: Response, fallback: string): Promise<T> {
  if (!response.ok) throw new Error(fallback)
  return (await response.json()) as T
}

export async function listBatches(keyword = ''): Promise<ReviewBatch[]> {
  const query = new URLSearchParams({ size: '200' })
  if (keyword) query.set('keyword', keyword)
  const payload = await json<{ items: ReviewBatch[] }>(
    await request(`/api/marker-review/batches?${query}`),
    '核对批次读取失败',
  )
  return payload.items
}

export async function createBatch(values: {
  route_id: number
  route_version: string
  operator: string
  remark: string
  points: CheckSubmission[]
  client_batch_ref?: string
}): Promise<BatchDetail> {
  return json<BatchDetail>(
    await request('/api/marker-review/batches', {
      method: 'POST',
      body: JSON.stringify(values),
    }),
    '交办核对失败',
  )
}

export async function getBatch(batchId: number): Promise<BatchDetail> {
  return json<BatchDetail>(
    await request(`/api/marker-review/batches/${batchId}`),
    '核对批次详情读取失败',
  )
}

export async function submitCheck(
  batchId: number,
  payload: CheckSubmission,
): Promise<{ ok: boolean; created: boolean; message: string; entry: ReviewCheck }> {
  return json(
    await request(`/api/marker-review/batches/${batchId}/checks`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
    '提交回执失败',
  )
}

export async function requestRouteChange(values: {
  桩号: string
  new_position: string
  route_id: number
  route_version?: string
  requested_at?: string
  负责人: string
  batch_id?: number
}): Promise<{ ok: boolean; message: string }> {
  return json(
    await request('/api/marker-review/route-changes', {
      method: 'POST',
      body: JSON.stringify(values),
    }),
    '线路更正登记失败',
  )
}

export async function getCalibration(routeId: number): Promise<Calibration> {
  return json<Calibration>(
    await request(`/api/marker-review/routes/${routeId}/calibration`),
    '片区校核读取失败',
  )
}

export async function redispatch(
  routeId: number,
  batchId?: number,
): Promise<{ ok: boolean; message: string; entry?: ReviewBatch; receipt_ids?: string[] }> {
  return json(
    await request(`/api/marker-review/routes/${routeId}/redispatch`, {
      method: 'POST',
      body: JSON.stringify(batchId ? { batch_id: batchId } : {}),
    }),
    '重新派发失败',
  )
}

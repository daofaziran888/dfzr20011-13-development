import { createRouter, createWebHistory } from 'vue-router'

import Overview from '@/views/Overview.vue'
import MarkerReviewView from '@/views/MarkerReviewView.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    // 固定路径必须排在 /:moduleKey 前面
    { path: '/marker-review', name: 'marker-review', component: MarkerReviewView },
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router

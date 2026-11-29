<script setup lang="ts">
import { computed } from "vue"
import type { Position } from "../api/types"
import { covarianceEllipse, fitMetricGrid } from "../planGeometry"

const props = defineProps<{ position: Position; alertType: string }>()
const pixels = 250
const smoke = computed(() => props.alertType === "SMOKE")
const location = computed(() => {
  if (props.position.status !== "ESTIMATED") return null
  const [x, y] = props.position.xyz ?? []
  return Number.isFinite(x) && Number.isFinite(y) ? { x, y } : null
})
const bands = computed(() => {
  const point = location.value
  const covariance = props.position.covariance
  if (!point || !covariance) return []
  return [2, 1.6, 1.2, 0.8, 0.4].flatMap((scale) => {
    const ring = covarianceEllipse(covariance, scale)
    if (!ring) return []
    return [ring.map(({ dx, dy }) => ({ x: point.x + dx, y: point.y + dy }))]
  })
})
const grid = computed(() => fitMetricGrid(location.value ? [location.value, ...bands.value.flat()] : []))
const toX = (value: number) => ((value - grid.value.minX) / grid.value.side) * pixels
const toY = (value: number) => pixels - ((value - grid.value.minY) / grid.value.side) * pixels
const polygons = computed(() => bands.value.map((ring) =>
  ring.map(({ x, y }) => `${toX(x)},${toY(y)}`).join(" "),
))
const formatTick = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 })
</script>

<template>
  <div class="position-map">
    <svg viewBox="-44 -12 310 292" role="img" aria-label="定位板坐标系下的多摄融合位置">
      <rect width="250" height="250" fill="#f4f6fa" />
      <line v-for="tick in grid.xTicks" :key="tick" :x1="toX(tick)" :x2="toX(tick)"
        y1="0" y2="250" stroke="#b3bfcc" stroke-width="0.6" />
      <line v-for="tick in grid.yTicks" :key="tick" x1="0" x2="250" :y1="toY(tick)" :y2="toY(tick)"
        stroke="#b3bfcc" stroke-width="0.6" />
      <polygon v-for="(ring, index) in polygons" :key="index" :points="ring"
        :fill="smoke ? '#52759b' : '#e34122'" opacity="0.22" />
      <circle :cx="toX(0)" :cy="toY(0)" r="2.5" fill="#344454" />
      <circle v-if="location" :cx="toX(location.x)" :cy="toY(location.y)" r="3"
        :fill="smoke ? '#244e7d' : '#9d2015'" />
      <g font-size="8" fill="#344454">
        <text v-for="tick in grid.xTicks" :key="tick" :x="toX(tick)" y="263"
          text-anchor="middle">{{ formatTick.format(tick) }}</text>
        <text v-for="tick in grid.yTicks" :key="tick" x="-7" :y="toY(tick) + 3"
          text-anchor="end">{{ formatTick.format(tick) }}</text>
      </g>
      <text x="250" y="277" text-anchor="end" font-size="9">X (m)</text>
      <text x="-40" y="-3" font-size="9">Y (m)</text>
    </svg>
    <p v-if="location">{{ smoke ? "烟雾观测位置，不代表起火点" : "明火根部估计" }}：
      ({{ location.x.toFixed(2) }}, {{ location.y.toFixed(2) }}) m · {{ position.support_camera_ids.length }} 路参与</p>
    <p v-else>当前证据不足，无法定位，不画热点。</p>
    <p v-if="location && !polygons.length">未取得有效的不确定范围，只显示估计点。</p>
    <p class="hint">深灰点是定位板原点。网格根据观测自动缩放，不代表房间边界。颜色是位置估计，不是实测温度或火焰尺寸。</p>
  </div>
</template>

<style scoped>
.position-map svg { display: block; width: min(100%, 460px); }
</style>

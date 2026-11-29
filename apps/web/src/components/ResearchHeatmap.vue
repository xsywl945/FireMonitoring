<script setup lang="ts">
import { computed } from "vue"
import type { Position } from "../api/types"
import { covarianceEllipse } from "../planGeometry"

const props = defineProps<{ position: Position }>()
const side = 2.5
const px = 250
const ticks = [0, 0.5, 1, 1.5, 2, 2.5]
const toX = (value: number) => (value / side) * px
const toY = (value: number) => px - toX(value)
const projected = computed(() => {
  if (props.position.status !== "ESTIMATED") return null
  const [x, y] = props.position.xyz ?? []
  return Number.isFinite(x) && Number.isFinite(y) ? { x, y } : null
})
const inBounds = computed(() => {
  const value = projected.value
  return value && value.x >= 0 && value.x <= side && value.y >= 0 && value.y <= side ? value : null
})
const rings = computed(() => {
  const point = inBounds.value
  const covariance = props.position.covariance
  if (!point || !covariance) return []
  return [2, 1.6, 1.2, 0.8, 0.4].flatMap((scale) => {
    const ring = covarianceEllipse(covariance, scale)
    if (!ring) return []
    return [ring.map(({ dx, dy }) => `${toX(point.x + dx)},${toY(point.y + dy)}`).join(" ")]
  })
})
</script>

<template>
  <div class="research-map">
    <svg viewBox="-32 -12 298 292" role="img" aria-label="标定板坐标系下的火点估计">
      <svg width="250" height="250" overflow="hidden">
        <rect width="250" height="250" fill="#f4f6fa" />
        <g v-for="tick in ticks" :key="tick" stroke="#b3bfcc" stroke-width="0.6">
          <line :x1="toX(tick)" :x2="toX(tick)" y1="0" y2="250" />
          <line x1="0" x2="250" :y1="toY(tick)" :y2="toY(tick)" />
        </g>
        <polygon v-for="(ring, index) in rings" :key="index" :points="ring" fill="#e34122" opacity="0.22" />
        <circle v-if="inBounds" :cx="toX(inBounds.x)" :cy="toY(inBounds.y)" r="3" fill="#9d2015" />
      </svg>
      <g v-for="tick in ticks" :key="tick" font-size="8" fill="#344454">
        <text :x="toX(tick)" y="263" text-anchor="middle">{{ tick }}</text>
        <text x="-7" :y="toY(tick) + 3" text-anchor="end">{{ tick }}</text>
      </g>
      <text x="250" y="277" text-anchor="end" font-size="9">X (m)</text>
      <text x="-30" y="-3" font-size="9">Y (m)</text>
    </svg>
    <p v-if="inBounds">估计位置 ({{ inBounds.x.toFixed(2) }}, {{ inBounds.y.toFixed(2) }}) m · {{ position.support_camera_ids.length }} 路参与</p>
    <p v-else-if="projected">估计位置在 2.5 × 2.5 米展示区外，不画热点。</p>
    <p v-else>当前证据不足，无法定位，不画热点。</p>
    <p v-if="inBounds && !rings.length">未取得有效的不确定范围，只显示估计点。</p>
    <p class="hint">颜色只表示定位估计的相对集中程度，不是实测温度、火焰尺寸或已校准概率。</p>
  </div>
</template>

<style scoped>
.research-map svg { display: block; width: min(100%, 440px); }
</style>

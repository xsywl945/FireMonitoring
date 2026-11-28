export interface PlanOffset {
  dx: number
  dy: number
}

export function covarianceEllipse(covariance: number[][], sigma = 1): PlanOffset[] | null {
  if (covariance.length < 2 || covariance[0].length < 2 || covariance[1].length < 2) return null
  const a = covariance[0][0]
  const b = (covariance[0][1] + covariance[1][0]) / 2
  const c = covariance[1][1]
  const half = (a + c) / 2
  const root = Math.sqrt(Math.max(((a - c) / 2) ** 2 + b * b, 0))
  const major = half + root
  const minor = half - root
  if (!(major > 0)) return null
  let vx = b
  let vy = major - a
  if (Math.hypot(vx, vy) < 1e-9) {
    vx = 1
    vy = 0
  }
  const scale = Math.hypot(vx, vy)
  vx /= scale
  vy /= scale
  const radiusMajor = sigma * Math.sqrt(major)
  const radiusMinor = sigma * Math.sqrt(Math.max(minor, 0))
  const steps = 32
  const points: PlanOffset[] = []
  for (let index = 0; index < steps; index += 1) {
    const angle = (index / steps) * Math.PI * 2
    const along = radiusMajor * Math.cos(angle)
    const across = radiusMinor * Math.sin(angle)
    points.push({ dx: along * vx - across * vy, dy: along * vy + across * vx })
  }
  return points
}

export function ellipseFromPose(radii: number[], axes: number[][]): PlanOffset[] | null {
  const covariance = [
    [0, 0],
    [0, 0],
  ]
  for (let axis = 0; axis < radii.length; axis += 1) {
    const sx = axes[0]?.[axis] ?? 0
    const sy = axes[1]?.[axis] ?? 0
    const sigma = radii[axis] / 2
    const variance = sigma * sigma
    covariance[0][0] += sx * variance * sx
    covariance[0][1] += sx * variance * sy
    covariance[1][0] += sy * variance * sx
    covariance[1][1] += sy * variance * sy
  }
  return covarianceEllipse([
    [covariance[0][0], covariance[0][1], 0],
    [covariance[1][0], covariance[1][1], 0],
    [0, 0, 0],
  ])
}

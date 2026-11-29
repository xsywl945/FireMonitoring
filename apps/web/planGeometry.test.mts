import assert from "node:assert/strict"
import { covarianceEllipse, fitMetricGrid } from "./src/planGeometry.ts"

const circle = covarianceEllipse(
  [
    [0.04, 0, 0],
    [0, 0.04, 0],
    [0, 0, 0.01],
  ],
  1,
)
if (circle === null) throw new Error("circle")
const reach = Math.max(...circle.map((item) => Math.hypot(item.dx, item.dy)))
assert.ok(Math.abs(reach - 0.2) < 1e-6)

const flat = covarianceEllipse(
  [
    [0.01, 0, 0],
    [0, 0.04, 0],
    [0, 0, 0.01],
  ],
  1,
)
if (flat === null) throw new Error("flat")
const xs = flat.map((item) => Math.abs(item.dx))
const ys = flat.map((item) => Math.abs(item.dy))
assert.ok(Math.abs(Math.max(...xs) - 0.1) < 1e-6)
assert.ok(Math.abs(Math.max(...ys) - 0.2) < 1e-6)
assert.equal(covarianceEllipse([[0, 0], [0, 0]]), null)

assert.equal(covarianceEllipse([[1, 2], [2, 1]]), null)
assert.equal(covarianceEllipse([[Infinity, 0], [0, 1]]), null)

for (const inputs of [
  [],
  [{ x: 0.01, y: -0.03 }],
  [{ x: 14.5, y: -8.0 }, { x: -2.0, y: 1.0 }],
  [{ x: -12.5, y: -6.4 }, { x: 37.1, y: 45.0 }],
]) {
  const fit = fitMetricGrid(inputs)
  assert.ok(fit.side > 0)
  assert.ok(fit.xTicks.length <= 11)
  assert.equal(fit.xTicks.length, fit.yTicks.length)
  for (const { x, y } of [{ x: 0, y: 0 }, ...inputs]) {
    assert.ok(x >= fit.minX && x <= fit.minX + fit.side)
    assert.ok(y >= fit.minY && y <= fit.minY + fit.side)
  }
}

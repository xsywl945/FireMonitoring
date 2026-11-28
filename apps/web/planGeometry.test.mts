import assert from "node:assert/strict"
import { covarianceEllipse } from "./src/planGeometry.ts"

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

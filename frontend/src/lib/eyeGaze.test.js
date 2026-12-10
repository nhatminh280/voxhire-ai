// eyeGaze must match the server's eye_gaze (ai-services/app/proctor/video/features.py). The fixtures below were made
// by running the Python function on random eyes (only the 10 eye landmarks matter; the rest of the mesh is filler).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { blendshapeMap, eyeGaze, eyesAway } from './eyeGaze.js'

const CASES = [{"points":{"33":[0.37,0.44513918655100904],"133":[0.43000000000000005,0.4503657230826906],"159":[0.4,0.438],"145":[0.4,0.462],"468":[0.3947434263446416,0.45298813924244113],"362":[0.63,0.44881025499272476],"263":[0.57,0.4476216140824974],"386":[0.6,0.438],"374":[0.6,0.462],"473":[0.5843338440879692,0.446805862826539]},"bs":{"eyeLookOutLeft":0.796,"eyeLookInLeft":0.824,"eyeLookInRight":0.057,"eyeLookOutRight":0.818,"eyeLookUpLeft":0.367,"eyeLookDownLeft":0.852,"eyeLookUpRight":0.443,"eyeLookDownRight":0.799},"w":640,"h":480,"expect":[-0.07954218191051651,-0.35801893757778724]},{"points":{"33":[0.37,0.44972071200845654],"133":[0.43000000000000005,0.4478709070689132],"159":[0.4,0.448],"145":[0.4,0.452],"468":[0.4107588825033393,0.4531899321950846],"362":[0.63,0.45145880818097167],"263":[0.57,0.454783332849241],"386":[0.6,0.438],"374":[0.6,0.462],"473":[0.5949784368255306,0.45469600326262233]},"bs":{"eyeLookOutLeft":0.825,"eyeLookInLeft":0.072,"eyeLookInRight":0.787,"eyeLookOutRight":0.774,"eyeLookUpLeft":0.894,"eyeLookDownLeft":0.115,"eyeLookUpRight":0.751,"eyeLookDownRight":0.881},"w":1280,"h":720,"expect":[0.5019928520371311,0.1623301299997711]},{"points":{"33":[0.37,0.44590257376850906],"133":[0.43000000000000005,0.4473262335808324],"159":[0.4,0.448],"145":[0.4,0.452],"468":[0.38079711959554213,0.4497358678579942],"362":[0.63,0.45114134767662467],"263":[0.57,0.448317339935742],"386":[0.6,0.448],"374":[0.6,0.452],"473":[0.5936303617706709,0.44612951847184723]},"bs":{"eyeLookOutLeft":0.781,"eyeLookInLeft":0.133,"eyeLookInRight":0.127,"eyeLookOutRight":0.474,"eyeLookUpLeft":0.065,"eyeLookDownLeft":0.596,"eyeLookUpRight":0.303,"eyeLookDownRight":0.878},"w":1280,"h":720,"expect":[-0.04895835733145108,-0.6912499999999999]},{"points":{"33":[0.37,0.44987642148373647],"133":[0.43000000000000005,0.4456286116141347],"159":[0.4,0.438],"145":[0.4,0.462],"468":[0.3893607467540528,0.45202302720011245],"362":[0.63,0.4529146045715549],"263":[0.57,0.4501788522979413],"386":[0.6,0.438],"374":[0.6,0.462],"473":[0.5987869691604083,0.44945572139753864]},"bs":{"eyeLookOutLeft":0.883,"eyeLookInLeft":0.633,"eyeLookInRight":0.747,"eyeLookOutRight":0.237,"eyeLookUpLeft":0.156,"eyeLookDownLeft":0.329,"eyeLookUpRight":0.752,"eyeLookDownRight":0.339},"w":640,"h":480,"expect":[0.0789375285147399,0.044290070570728333]},{"points":{"33":[0.37,0.4532989350442664],"133":[0.43000000000000005,0.44951698087829656],"159":[0.4,0.448],"145":[0.4,0.452],"468":[0.3871908556755576,0.4510253726486423],"362":[0.63,0.45046407104546626],"263":[0.57,0.4539432801824893],"386":[0.6,0.438],"374":[0.6,0.462],"473":[0.5965423722039046,0.4494106302581649]},"bs":{"eyeLookOutLeft":0.531,"eyeLookInLeft":0.182,"eyeLookInRight":0.225,"eyeLookOutRight":0.816,"eyeLookUpLeft":0.647,"eyeLookDownLeft":0.103,"eyeLookUpRight":0.327,"eyeLookDownRight":0.346},"w":640,"h":480,"expect":[-0.23240627886890045,0.28855795523760813]},{"points":{"33":[0.37,0.4503986659627755],"133":[0.43000000000000005,0.44662597608071886],"159":[0.4,0.438],"145":[0.4,0.462],"468":[0.3848596009374958,0.444299102461746],"362":[0.63,0.45268518165837107],"263":[0.57,0.4543106891586942],"386":[0.6,0.438],"374":[0.6,0.462],"473":[0.6171124515891724,0.445872639209416]},"bs":{"eyeLookOutLeft":0.492,"eyeLookInLeft":0.583,"eyeLookInRight":0.806,"eyeLookOutRight":0.679,"eyeLookUpLeft":0.6,"eyeLookDownLeft":0.656,"eyeLookUpRight":0.305,"eyeLookDownRight":0.431},"w":640,"h":480,"expect":[-0.4880519330391627,0.19963523216814216]},{"points":{"33":[0.37,0.447240956387398],"133":[0.43000000000000005,0.4475782214100408],"159":[0.4,0.438],"145":[0.4,0.462],"468":[0.41139543216086655,0.4532324868184337],"362":[0.63,0.45057022350039266],"263":[0.57,0.4527009489296163],"386":[0.6,0.448],"374":[0.6,0.452],"473":[0.6141363259226488,0.4544843481047798]},"bs":{"eyeLookOutLeft":0.094,"eyeLookInRight":0.719,"eyeLookOutRight":0.68,"eyeLookUpLeft":0.703,"eyeLookDownLeft":0.773},"w":640,"h":480,"expect":[-0.0027008225795129848,-0.28369753712794277]},{"points":null,"bs":{"eyeLookOutLeft":0.26,"eyeLookInRight":0.298,"eyeLookDownLeft":0.599,"eyeLookDownRight":0.648},"w":1280,"h":720,"expect":[0.34875,-0.7793749999999999]}]

const mesh = (pts) => {
  if (!pts) return null
  const out = Array.from({ length: 478 }, () => ({ x: 0.5, y: 0.5 }))
  for (const [i, [x, y]] of Object.entries(pts)) out[Number(i)] = { x, y }
  return out
}

test('matches the server measure on the fixtures', () => {
  for (const c of CASES) {
    const got = eyeGaze(mesh(c.points), c.bs, c.w, c.h)
    for (const i of [0, 1]) {
      if (c.expect[i] == null) assert.equal(got[i], null)
      else assert.ok(Math.abs(got[i] - c.expect[i]) < 1e-6, `${got[i]} vs ${c.expect[i]}`)
    }
  }
})

test('no landmarks and no blendshapes give nothing', () => {
  assert.deepEqual(eyeGaze(null, {}, 640, 480), [null, null])
})

test('blendshapeMap reads the category list', () => {
  assert.deepEqual(blendshapeMap([{ categoryName: 'eyeLookInLeft', score: 0.2 }, { score: 1 }]), { eyeLookInLeft: 0.2 })
  assert.deepEqual(blendshapeMap(undefined), {})
})

test('eyesAway is strict at the limit and skips a missing axis', () => {
  assert.equal(eyesAway([0.25, 0], [0, 0]), false)
  assert.equal(eyesAway([0.26, 0], [0, 0]), true)
  assert.equal(eyesAway([0.41, 0], [0, 0], 0.4), true)
  assert.equal(eyesAway([null, -0.5], [0, 0]), true)
  assert.equal(eyesAway([null, null], [0, 0]), false)
  assert.equal(eyesAway([0.9, 0.9], null), false)
})

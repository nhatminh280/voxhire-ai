import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import {
  describeDevices,
  describeDiff,
  diffDevices,
  hasChanges,
  normalizeDevices,
} from './deviceDiff.js'

const dev = (kind, deviceId, label = '') => ({ kind, deviceId, label, groupId: 'g' })

const LAPTOP = [
  dev('videoinput', 'cam1', 'FaceTime HD Camera'),
  dev('audioinput', 'default', 'Default - Built-in Microphone'),
  dev('audioinput', 'mic1', 'Built-in Microphone'),
  dev('audiooutput', 'default', 'Default - Built-in Speakers'),
  dev('audiooutput', 'communications', 'Communications - Built-in Speakers'),
  dev('audiooutput', 'spk1', 'Built-in Speakers'),
]

describe('media devices', () => {
  it('lists cameras, microphones and speakers without the default aliases', () => {
    const list = normalizeDevices(LAPTOP)
    assert.deepEqual(list.map((d) => d.key), ['camera:cam1', 'microphone:mic1', 'speaker:spk1'])
    assert.equal(
      describeDevices(list),
      '1 camera (FaceTime HD Camera), 1 microphone (Built-in Microphone), 1 speaker (Built-in Speakers)',
    )
    assert.equal(describeDevices([]), 'no camera, microphone or speaker')
  })

  it('reports what was plugged in or out, with labels', () => {
    const before = normalizeDevices(LAPTOP)
    const after = normalizeDevices([
      ...LAPTOP.filter((d) => d.deviceId !== 'cam1'),
      dev('audioinput', 'mic2', 'AirPods'),
      dev('audiooutput', 'spk2', 'AirPods'),
    ])
    const diff = diffDevices(before, after)
    assert.ok(hasChanges(diff))
    assert.equal(
      describeDiff(diff),
      'added: microphone (AirPods), speaker (AirPods); removed: camera (FaceTime HD Camera)',
    )
    assert.equal(hasChanges(diffDevices(before, normalizeDevices(LAPTOP))), false)
  })

  it('compares counts only while the ids are hidden (no permission yet)', () => {
    const hidden = normalizeDevices([dev('videoinput', ''), dev('audioinput', '')])
    const granted = normalizeDevices([dev('videoinput', 'cam1', 'Cam'), dev('audioinput', 'mic1', 'Mic')])
    assert.equal(hasChanges(diffDevices(hidden, granted)), false) // the grant is not a change
    const more = normalizeDevices([dev('videoinput', ''), dev('videoinput', ''), dev('audioinput', '')])
    assert.equal(describeDiff(diffDevices(hidden, more)), 'added: camera')
  })
})

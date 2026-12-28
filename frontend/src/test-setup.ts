import { cleanup, configure } from '@testing-library/react'
import { afterEach, beforeEach, vi } from 'vitest'
import { queryClient } from './api'

// The default of 1 s can be too short on a busy machine.
configure({ asyncUtilTimeout: 4000 })

// jsdom has neither. The browser tests use the real ones.
HTMLDialogElement.prototype.showModal = function () {
  this.open = true
}
HTMLDialogElement.prototype.close = function () {
  if (!this.open) return
  this.open = false
  this.dispatchEvent(new Event('close'))
}

beforeEach(() => {
  vi.stubGlobal('matchMedia', () => new EventTarget())
})

afterEach(() => {
  cleanup()
  queryClient.clear()
  localStorage.clear()
  vi.unstubAllGlobals()
})

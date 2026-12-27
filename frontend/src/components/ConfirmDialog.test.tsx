import { QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { expect, test, vi } from 'vitest'
import { ApiError, queryClient } from '../api'
import { ConfirmDialog } from './ConfirmDialog'

function open(onConfirm: () => Promise<unknown>) {
  const onClose = vi.fn()
  render(
    <QueryClientProvider client={queryClient}>
      <ConfirmDialog title="Pause?" confirmLabel="Pause" onConfirm={onConfirm} onClose={onClose}>
        No job starts.
      </ConfirmDialog>
    </QueryClientProvider>,
  )
  return onClose
}

test('cancelling does nothing but close', () => {
  const onConfirm = vi.fn()
  const onClose = open(onConfirm)
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
  expect(onClose).toHaveBeenCalledOnce()
  expect(onConfirm).not.toHaveBeenCalled()
})

test('it closes only once the action has worked, and cannot be confirmed twice meanwhile', async () => {
  let finish = () => {}
  const onClose = open(() => new Promise<void>((resolve) => (finish = resolve)))
  const confirm = screen.getByRole<HTMLButtonElement>('button', { name: 'Pause' })
  fireEvent.click(confirm)
  await waitFor(() => expect(confirm.disabled).toBe(true))
  expect(onClose).not.toHaveBeenCalled()
  finish()
  await waitFor(() => expect(onClose).toHaveBeenCalledOnce())
})

test('a failed action is explained, and the dialog stays', async () => {
  const onClose = open(() => Promise.reject(new ApiError(409, 'It has already ended.')))
  fireEvent.click(screen.getByRole('button', { name: 'Pause' }))
  expect((await screen.findByRole('alert')).textContent).toBe('It has already ended.')
  expect(onClose).not.toHaveBeenCalled()
})

import { cleanup, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { useQuickEntryBridge } from '@/app/contrib/hooks/use-quick-entry-bridge'
import * as quickEntry from '@/store/quick-entry'
import {
  getComposerModelSelection,
  markComposerSelectionManual,
  setCurrentModel,
  setCurrentModelTransient,
  setCurrentProvider,
  setCurrentProviderTransient
} from '@/store/session'

// A pick left over from an earlier chat.
function leftoverPick() {
  setCurrentModel('picked/model')
  setCurrentProvider('picked')
  markComposerSelectionManual()
}

describe('quick entry and fallback display never steer a new chat', () => {
  beforeEach(() => window.localStorage.clear())
  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('quick entry drops the leftover pick before it creates its chat', async () => {
    let handler: Parameters<typeof quickEntry.setQuickEntrySubmitHandler>[0] = null
    vi.spyOn(quickEntry, 'setQuickEntrySubmitHandler').mockImplementation(next => {
      handler = next
    })
    const sourceAtCreate: string[] = []
    leftoverPick()

    renderHook(() =>
      useQuickEntryBridge({
        submitText: vi.fn() as never,
        submitTextToNewSession: async () => {
          sourceAtCreate.push(getComposerModelSelection().source)

          return { runtimeSessionId: 'r', sessionId: 's' }
        }
      })
    )
    await handler!({ correlationId: 'c', target: quickEntry.QUICK_TARGET_NEW, text: 'hi' } as never)

    expect(sourceAtCreate).toEqual(['default'])
  })

  it('a fallback model painted by the runtime is not saved as the choice', () => {
    leftoverPick()
    setCurrentModelTransient('fallback/model')
    setCurrentProviderTransient('fallback')

    expect(getComposerModelSelection()).toMatchObject({ model: 'picked/model', provider: 'picked' })
  })
})

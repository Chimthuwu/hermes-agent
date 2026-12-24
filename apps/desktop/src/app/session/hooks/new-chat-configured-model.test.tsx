import { beforeEach, describe, expect, it } from 'vitest'

import {
  markComposerSelectionManual,
  setCurrentModel,
  setCurrentModelSource,
  setCurrentProvider
} from '@/store/session'

import { desktopSessionCreateParams } from './use-session-actions/session-create-request'

describe('new chats start on the configured model', () => {
  beforeEach(() => {
    window.localStorage.clear()
    setCurrentModel('picked/model')
    setCurrentProvider('picked')
    markComposerSelectionManual()
  })

  it('sends a pick made in the draft', async () => {
    await expect(desktopSessionCreateParams('')).resolves.toMatchObject({ model: 'picked/model', provider: 'picked' })
  })

  it('omits the saved pick for chats made without a picker (new tab)', async () => {
    const params = await desktopSessionCreateParams('', undefined, undefined, false, true, false)

    expect(params).not.toHaveProperty('model')
    expect(params).not.toHaveProperty('provider')
  })

  it('omits an earlier pick once a new chat resets the source', async () => {
    setCurrentModelSource('default')
    const params = await desktopSessionCreateParams('')

    expect(params).not.toHaveProperty('model')
    expect(params).not.toHaveProperty('provider')
  })
})

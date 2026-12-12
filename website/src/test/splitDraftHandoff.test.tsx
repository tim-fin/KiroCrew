/**
 * Split View's draft hand-off: the chat opened into split view shows its
 * unsent draft in its pane's composer, the pane's draft is the only copy
 * while split view is open, and leaving split view (or the page's next mount
 * after leaving it by reload or navigation) hands the pane's draft back.
 */
import { act, render } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { __resetPaneDraftsForTests, mergePaneDraft } from '../utils/chatPaneDrafts'
import { createComposerDraftStore } from '../chat-core/composer/draftStore'
import { useComposerDraftStores } from '../pages/chat/page/composerDrafts'
import { SPLIT_DRAFT_HANDOFF_KEY, followSplitDraftHandoff, useSplitDraftHandoff } from '../pages/chat/page/splitDraftHandoff'
import { useChatPaneDraft } from '../components/useChatPaneDraft'
import type { PasteBlock } from '../utils/pasteTokens'

type PaneHandle = ReturnType<typeof useChatPaneDraft>

afterEach(() => {
  vi.restoreAllMocks()
  sessionStorage.removeItem(SPLIT_DRAFT_HANDOFF_KEY)
  __resetPaneDraftsForTests()
})

function Pane({ slot, onDraft }: { slot: string; onDraft: (d: PaneHandle) => void }) {
  onDraft(useChatPaneDraft(slot))
  return null
}

function renderPage(text: string, files: string[] = [], at = { slot: 'slot-a', splitOn: false }) {
  const composerDraft = createComposerDraftStore(text)
  const composerSlotRef = { current: at.slot as string | null }
  const pendingFilesRef = { current: files }
  const pasteBlocksRef = { current: [] as PasteBlock[] }
  const out: { pane: PaneHandle | null; stores: ReturnType<typeof useComposerDraftStores> | null } = { pane: null, stores: null }
  function Page({ splitOn }: { splitOn: boolean }) {
    const stores = useComposerDraftStores()
    out.stores = stores
    useSplitDraftHandoff({
      splitOn, composerSlotRef, composerDraft, stores, pendingFilesRef, pasteBlocksRef,
      setPendingFiles: (next) => { pendingFilesRef.current = typeof next === 'function' ? next(pendingFilesRef.current) : next },
      setPasteBlocks: (next) => { pasteBlocksRef.current = next },
    })
    return splitOn ? <Pane slot="slot-a" onDraft={(d) => { out.pane = d }} /> : null
  }
  const view = render(<Page splitOn={at.splitOn} />)
  const split = (on: boolean) => view.rerender(<Page splitOn={on} />)
  return { composerDraft, composerSlotRef, pendingFilesRef, out, split, unmount: view.unmount }
}

describe('Split View draft hand-off', () => {
  it('moves the unsent draft and its files into the pane that opens the chat', () => {
    const page = renderPage('teh recieve', ['/workspace/project/a.txt'])
    page.split(true)
    expect(page.out.pane?.input).toBe('teh recieve')
    expect(page.out.pane?.pendingFiles).toEqual(['/workspace/project/a.txt'])
    expect(page.composerDraft.get()).toBe('')
    expect(page.out.stores?.drafts.current['slot-a'] ?? '').toBe('')
  })

  it('moves nothing when the hand-off cannot be recorded', () => {
    const setItem = Storage.prototype.setItem
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (key === SPLIT_DRAFT_HANDOFF_KEY) throw new DOMException('full', 'QuotaExceededError')
      setItem.call(this, key, value)
    })
    const page = renderPage('teh recieve')
    page.split(true)
    expect(page.out.pane?.input).toBe('')
    expect(page.composerDraft.get()).toBe('teh recieve')
  })

  it('hands the edited pane draft back to the page composer on leaving', () => {
    const page = renderPage('teh recieve')
    page.split(true)
    act(() => { page.out.pane?.setInput('the receive') })
    page.split(false)
    expect(page.composerDraft.get()).toBe('the receive')
  })

  it('leaves the page draft empty when the pane sent it', () => {
    const page = renderPage('teh recieve', ['/workspace/project/a.txt'])
    page.split(true)
    act(() => { page.out.pane?.setInput(''); page.out.pane?.setPendingFiles([]) })
    page.split(false)
    expect(page.composerDraft.get()).toBe('')
    expect(page.pendingFilesRef.current).toEqual([])
  })

  it('keeps text that reached the page composer during split view', () => {
    const page = renderPage('draft')
    page.split(true)
    act(() => { page.out.pane?.setInput('draft edited') })
    page.composerDraft.set('answer')
    page.split(false)
    expect(page.composerDraft.get()).toContain('answer')
    expect(page.composerDraft.get()).toContain('draft edited')
  })

  it('writes the stored draft when the page has moved to another chat', () => {
    const page = renderPage('teh recieve')
    page.split(true)
    act(() => { page.out.pane?.setInput('the receive') })
    page.composerSlotRef.current = 'slot-b'
    page.split(false)
    expect(page.out.stores?.drafts.current['slot-a']).toBe('the receive')
  })

  it('hands the draft back from the replacement after the pane switched its memory mode', () => {
    const page = renderPage('teh recieve')
    page.split(true)
    // The pane switch: its draft is re-parked under the replacement, which the page now shows.
    act(() => { page.out.pane?.setInput('') })
    mergePaneDraft('slot-b', 'teh recieve', [])
    followSplitDraftHandoff('slot-a', 'slot-b')
    page.composerSlotRef.current = 'slot-b'
    page.split(false)
    expect(page.composerDraft.get()).toBe('teh recieve')
  })

  it('hands the draft back from the replacement when storage refuses the followed record', () => {
    const page = renderPage('teh recieve')
    page.split(true)
    act(() => { page.out.pane?.setInput('') })
    mergePaneDraft('slot-b', 'teh recieve', [])
    const setItem = Storage.prototype.setItem
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (key === SPLIT_DRAFT_HANDOFF_KEY) throw new DOMException('full', 'QuotaExceededError')
      setItem.call(this, key, value)
    })
    followSplitDraftHandoff('slot-a', 'slot-b')
    page.composerSlotRef.current = 'slot-b'
    page.split(false)
    expect(page.composerDraft.get()).toBe('teh recieve')
  })

  it('keeps the earlier hand-off when the page remounts in split view on another chat with a draft', () => {
    const first = renderPage('teh recieve')
    first.split(true)
    first.unmount()
    const next = renderPage('other', [], { slot: 'slot-b', splitOn: true })
    next.split(false)
    expect(next.out.stores?.drafts.current['slot-a']).toBe('teh recieve')
  })

  it('does not bring a draft sent in split view back after a remount', () => {
    const first = renderPage('teh recieve')
    first.split(true)
    act(() => { first.out.pane?.setInput('') })
    first.unmount()
    const next = renderPage('')
    expect(next.composerDraft.get()).toBe('')
    next.split(true)
    expect(next.out.pane?.input).toBe('')
  })

  it('hands an edited draft back once after a remount, and splits again without doubling it', () => {
    const first = renderPage('teh recieve')
    first.split(true)
    act(() => { first.out.pane?.setInput('the receive') })
    first.unmount()
    const next = renderPage('')
    expect(next.composerDraft.get()).toBe('the receive')
    next.split(true)
    expect(next.out.pane?.input).toBe('the receive')
  })
})

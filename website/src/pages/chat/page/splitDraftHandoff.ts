import { useCallback, useEffect, useLayoutEffect, useRef, type Dispatch, type MutableRefObject, type SetStateAction } from 'react'

import type { ComposerDraftStore } from '../../../chat-core/composer/draftStore'
import { mergePaneDraft, takePaneDraft } from '../../../utils/chatPaneDrafts'
import { setDraft } from '../../../utils/chatDrafts'
import { setFileDraft } from '../../../utils/chatFileDrafts'
import { setPasteDraft } from '../../../utils/chatPasteDrafts'
import { carryPastes, mergeCarriedDraft, type PasteBlock } from '../../../utils/pasteTokens'
import { safeGetSessionItem, safeRemoveSessionItem, safeSetSessionItem } from '../../../utils/safeStorage'
import { registerModuleStateReset } from '../../../lib/moduleStateReset'
import type { ComposerDraftStores } from './composerDrafts'

/** The chat whose draft this tab moved into the pane store, until it comes back. */
export const SPLIT_DRAFT_HANDOFF_KEY = 'mc-split-draft-handoff'

/** This tab's followed record, read before storage: a refused write must not
 *  leave the hand-back looking under the replaced slot. */
let followed: string | null = null
function readHandoff(): string | null {
  return followed ?? safeGetSessionItem(SPLIT_DRAFT_HANDOFF_KEY)
}
registerModuleStateReset(() => { followed = null })

/** A pane's memory-mode switch re-parks its draft under the replacement
 *  `next`: the hand-off of `from` then comes back from `next`. */
export function followSplitDraftHandoff(from: string, next: string): void {
  if (readHandoff() !== from) return
  // The draft moves whatever storage says, so this tab keeps the record too.
  followed = next
  safeSetSessionItem(SPLIT_DRAFT_HANDOFF_KEY, next)
}

/**
 * Split View's draft hand-off. A Split View pane keeps its composer in its own
 * per-slot store (`chatPaneDrafts`), apart from this page's, so without this
 * the chat opened into split view showed an empty composer while its unsent
 * draft sat in the hidden page composer.
 *
 * Entering split view MOVES the page's draft of its chat (text, staged files,
 * collapsed pastes) into the pane store, where the pane showing that chat takes
 * it, and empties the page's copy: while split view is open the pane's draft is
 * the only one, so a draft sent or edited there cannot come back stale. The
 * moved chat is recorded in sessionStorage. Leaving split view, or the next
 * mount of this page after a reload or a navigation away in split view, takes
 * the pane's draft of that chat back into the page's, merged with anything
 * that reached the page composer meanwhile. If the hand-off cannot be
 * recorded, nothing moves and the page keeps its draft. Staged session
 * references stay with the page: a
 * pane cannot stage them.
 */
interface SplitDraftHandoffOptions {
  splitOn: boolean
  composerSlotRef: MutableRefObject<string | null>
  composerDraft: ComposerDraftStore
  stores: ComposerDraftStores
  pendingFilesRef: MutableRefObject<string[]>
  pasteBlocksRef: MutableRefObject<PasteBlock[]>
  setPendingFiles: Dispatch<SetStateAction<string[]>>
  setPasteBlocks: (blocks: PasteBlock[]) => void
}

export function useSplitDraftHandoff({
  splitOn, composerSlotRef, composerDraft, stores, pendingFilesRef, pasteBlocksRef, setPendingFiles, setPasteBlocks,
}: SplitDraftHandoffOptions) {
  const { drafts, fileDrafts, pasteDrafts, saveDrafts } = stores
  const enteredRef = useRef(false)
  // Put `slot`'s pane draft back into the page's: the live composer when it
  // shows `slot`, else the stored draft the slot restore reads.
  const handBack = useCallback((slot: string) => {
    followed = null
    safeRemoveSessionItem(SPLIT_DRAFT_HANDOFF_KEY)
    const parked = takePaneDraft(slot)
    if (!parked.text && !parked.files.length && !parked.pastes.length) return
    const live = composerSlotRef.current === slot
    const cur = live
      ? { text: composerDraft.get(), files: pendingFilesRef.current, pastes: pasteBlocksRef.current }
      : { text: drafts.current[slot] ?? '', files: fileDrafts.current[slot] ?? [], pastes: pasteDrafts.current[slot] ?? [] }
    const carried = carryPastes(parked.text, parked.pastes, cur.pastes)
    const text = parked.text ? mergeCarriedDraft(cur.text, carried) : cur.text
    const files = [...cur.files, ...parked.files.filter(f => !cur.files.includes(f))]
    if (live) {
      composerDraft.set(text)
      setPendingFiles(files)
      setPasteBlocks(carried.pastes)
      return
    }
    setDraft(drafts.current, slot, text)
    setFileDraft(fileDrafts.current, slot, files)
    setPasteDraft(pasteDrafts.current, slot, carried.pastes)
    saveDrafts()
  }, [composerSlotRef, composerDraft, pendingFilesRef, pasteBlocksRef, drafts, fileDrafts, pasteDrafts, saveDrafts, setPendingFiles, setPasteBlocks])
  // A layout effect: the pane showing the chat subscribed in its own layout
  // effect of this commit, so it takes the draft before the first paint.
  useLayoutEffect(() => {
    if (!splitOn || enteredRef.current) return
    enteredRef.current = true
    const slot = composerSlotRef.current
    const text = composerDraft.get()
    const files = pendingFilesRef.current
    const pastes = pasteBlocksRef.current
    if (!slot || readHandoff() || (!text && !files.length && !pastes.length)) return
    // A reload's record is kept. Recorded first: unrecorded, nothing moves. The live
    // composer then empties, the stored copy only once the pane's store is on disk.
    if (!safeSetSessionItem(SPLIT_DRAFT_HANDOFF_KEY, slot)) return
    const durable = mergePaneDraft(slot, text, files, pastes)
    composerDraft.set('')
    setPendingFiles([])
    setPasteBlocks([])
    if (!durable) return
    setDraft(drafts.current, slot, '')
    setFileDraft(fileDrafts.current, slot, [])
    setPasteDraft(pasteDrafts.current, slot, [])
    saveDrafts()
  }, [splitOn, composerSlotRef, composerDraft, pendingFilesRef, pasteBlocksRef, drafts, fileDrafts, pasteDrafts, saveDrafts, setPendingFiles, setPasteBlocks])
  // Passive: it runs after the panes parked their composers on unmount, and
  // after this page's slot restore and composer-key advance of the same commit.
  useEffect(() => {
    if (splitOn) return
    // A mount (enteredRef false) still owes the hand-back of a split this tab
    // left by reloading or navigating away.
    enteredRef.current = false
    const slot = readHandoff()
    if (slot) handBack(slot)
  }, [splitOn, handBack])
}

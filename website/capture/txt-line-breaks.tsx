/**
 * Isolated capture entry for a three-line .txt file opened in the file viewer's
 * preview, beside the same lines in a .md file.
 *
 * Renders through the real ContentRenderer with demo content only.
 * Theme comes from the query string: ?theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { initI18n } from '../src/i18n/all'
import { ContentRenderer } from '../src/components/ContentRenderer'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const NOTE = 'Team sync on Thursday\nBring the projector\nStart at nine sharp\n'

function Preview({ filePath }: { filePath: string }) {
  return (
    <section className="mb-8">
      <div className="mb-2 text-[12px] text-muted">{filePath}</div>
      <ContentRenderer
        isRichType={false}
        fileType="markdown"
        filePath={filePath}
        content={NOTE}
        editing={false}
        lang="plaintext"
        lineNums={false}
        wordWrap
        onChange={() => {}}
        onSave={() => {}}
        previewRef={{ current: null }}
        displayContent={NOTE}
        isMarkdown
      />
    </section>
  )
}

initI18n('en')
createRoot(document.getElementById('root')!).render(
  <div className="min-h-screen bg-bg text-text p-8" style={{ maxWidth: 720 }}>
    <Preview filePath="/workspace/project/notes.txt" />
    <Preview filePath="/workspace/project/notes.md" />
  </div>,
)

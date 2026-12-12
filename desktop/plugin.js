/**
 * cacheguard's desktop half: the report goes in the side panel, not in the chat.
 *
 * The Python plugin answers `/cacheguard report` in a Desktop chat with one line,
 * `::cacheguard{file="/…/report.html"}`, alone on its own line. This file claims that
 * line: it opens the page in the preview pane beside the chat and leaves one short
 * note where the line was. Without this half the line shows as text (nothing breaks).
 *
 * Imports are limited to @hermes/plugin-sdk, react and react/jsx-runtime; the file is
 * loaded uncompiled, so UI is jsx() calls, never JSX syntax.
 */

import { openPreview, TRANSCRIPT_DIRECTIVE_AREA, usePluginI18n } from '@hermes/plugin-sdk'
import { useEffect, useRef } from 'react'
import { jsx } from 'react/jsx-runtime'

const ID = 'cacheguard'

/** The page a directive names: an absolute .html path, nothing else. */
function reportPath(attrs) {
  const file = typeof attrs.file === 'string' ? attrs.file.trim() : ''
  return /^\/.*\.html?$/i.test(file) ? file : ''
}

function ReportNote({ attrs }) {
  const t = usePluginI18n(ID)
  const path = reportPath(attrs)
  const opened = useRef('')

  useEffect(() => {
    if (!path || opened.current === path) return
    opened.current = path
    // The pane needs source and url beside path (it reads url to show the file).
    openPreview({ kind: 'file', path, label: t('label'), previewKind: 'html', source: path, url: 'file://' + encodeURI(path) })
  }, [path, t])

  if (!path) return null
  return jsx('div', {
    className: 'text-sm text-(--ui-text-tertiary)',
    children: t('opened')
  })
}

export default {
  id: ID,
  name: 'cacheguard',
  register(ctx) {
    ctx.i18n.register({
      en: {
        label: 'cacheguard report',
        opened: 'Report opened in the panel.'
      }
    })
    ctx.register({
      id: 'report',
      area: TRANSCRIPT_DIRECTIVE_AREA,
      data: {
        name: 'cacheguard',
        render: ({ attrs }) => jsx(ReportNote, { attrs })
      }
    })
  }
}

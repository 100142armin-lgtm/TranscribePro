import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { I18nProvider } from '../i18n'
import { RecordingSafetyModal } from './RecordingSafetyModal'

const noop = () => {}

describe('RecordingSafetyModal', () => {
  it('renders nothing when alert is null', () => {
    const html = renderToStaticMarkup(
      createElement(
        I18nProvider,
        { initialLocale: 'zh', children: createElement(RecordingSafetyModal, {
          alert: null,
          onStopNow: noop,
          onContinue: noop,
          onStopAndSwitchPrivate: noop,
          onDismissStopped: noop,
        }) },
      ),
    )
    expect(html).toBe('')
  })

  it('renders Cloud 45-min countdown with Stop, Switch Private, and Continue controls', () => {
    const html = renderToStaticMarkup(
      createElement(
        I18nProvider,
        { initialLocale: 'zh', children: createElement(RecordingSafetyModal, {
          alert: {
            mode: 'countdown',
            reason: 'cloud_duration',
            offlineMode: false,
            secondsLeft: 24,
            thresholdMinutes: 45,
          },
          onStopNow: noop,
          onContinue: noop,
          onStopAndSwitchPrivate: noop,
          onDismissStopped: noop,
        }) },
      ),
    )
    expect(html).toContain('role="dialog"')
    expect(html).toContain('45 分钟')
    expect(html).toContain('24 秒')
    expect(html).toContain('立即停止')
    expect(html).toContain('停止并切换私密')
    expect(html).toContain('仍在外部通话，继续')
  })

  it('renders auto-stopped confirmation cleanly', () => {
    const html = renderToStaticMarkup(
      createElement(
        I18nProvider,
        { initialLocale: 'zh', children: createElement(RecordingSafetyModal, {
          alert: {
            mode: 'stopped',
            reason: 'silence',
            offlineMode: false,
            thresholdMinutes: 3,
          },
          onStopNow: noop,
          onContinue: noop,
          onStopAndSwitchPrivate: noop,
          onDismissStopped: noop,
        }) },
      ),
    )
    expect(html).toContain('已自动安全停止')
    expect(html).toContain('3 分钟')
    expect(html).toContain('我知道了')
  })
})

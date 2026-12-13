/**
 * Scene profiles — one workflow engine, multiple presets.
 * "Speak" is bilingual output (help me say it), not monologue journaling.
 */

export type SceneId = 'meeting' | 'lecture' | 'media' | 'customer' | 'speak'

export type SceneStream = 'receive' | 'send'

export interface SceneProfile {
  id: SceneId
  /** Primary stream direction this scene expects */
  stream: SceneStream
  /** Settings applied when the scene is selected */
  settings: {
    subtitle_mode: 'bilingual' | 'source_only' | 'target_only' | 'side_by_side'
    vad_silence_duration: number
    tts_mute: boolean
    auto_record: boolean
  }
  /** Default History AI summary mode */
  summaryMode: 'meeting' | 'lecture' | 'video' | 'story' | 'brief'
  /** Default History insight type */
  insightType: 'meeting' | 'tutorial' | 'news' | 'customer' | 'interview' | 'lecture' | 'media' | 'general'
  /** Prefer Meeting Brief button for this scene */
  preferBrief: boolean
  /** i18n keys */
  nameKey: string
  nameFallback: string
  hintKey: string
  hintFallback: string
}

export const SCENE_ORDER: SceneId[] = [
  'meeting',
  'lecture',
  'media',
  'customer',
  'speak',
]

export const SCENES: Record<SceneId, SceneProfile> = {
  meeting: {
    id: 'meeting',
    stream: 'receive',
    settings: {
      subtitle_mode: 'bilingual',
      vad_silence_duration: 1.3,
      tts_mute: false,
      auto_record: true,
    },
    summaryMode: 'meeting',
    insightType: 'meeting',
    preferBrief: true,
    nameKey: 'scene.meeting',
    nameFallback: 'Meeting',
    hintKey: 'scene.meeting_hint',
    hintFallback: 'Bilingual listen · decisions & action items',
  },
  lecture: {
    id: 'lecture',
    stream: 'receive',
    settings: {
      subtitle_mode: 'bilingual',
      vad_silence_duration: 1.0,
      tts_mute: false,
      auto_record: true,
    },
    summaryMode: 'lecture',
    insightType: 'lecture',
    preferBrief: false,
    nameKey: 'scene.lecture',
    nameFallback: 'Class / Lecture',
    hintKey: 'scene.lecture_hint',
    hintFallback: 'Lessons & talks · notes + glossary-friendly',
  },
  media: {
    id: 'media',
    stream: 'receive',
    settings: {
      subtitle_mode: 'bilingual',
      vad_silence_duration: 0.6,
      tts_mute: false,
      auto_record: true,
    },
    summaryMode: 'video',
    insightType: 'media',
    preferBrief: false,
    nameKey: 'scene.media',
    nameFallback: 'Video / Media',
    hintKey: 'scene.media_hint',
    hintFallback: 'Faster captions · timeline-style summary',
  },
  customer: {
    id: 'customer',
    stream: 'receive',
    settings: {
      subtitle_mode: 'bilingual',
      vad_silence_duration: 0.7,
      tts_mute: false,
      auto_record: true,
    },
    summaryMode: 'meeting',
    insightType: 'customer',
    preferBrief: true,
    nameKey: 'scene.customer',
    nameFallback: 'Customer call',
    hintKey: 'scene.customer_hint',
    hintFallback: 'Support & sales · issues and follow-ups',
  },
  speak: {
    id: 'speak',
    stream: 'send',
    settings: {
      subtitle_mode: 'bilingual',
      vad_silence_duration: 0.5,
      tts_mute: false,
      auto_record: true,
    },
    summaryMode: 'brief',
    insightType: 'general',
    preferBrief: false,
    nameKey: 'scene.speak',
    nameFallback: 'Help me speak',
    hintKey: 'scene.speak_hint',
    hintFallback: 'You speak → translate → play (not a diary)',
  },
}

export function isSceneId(value: unknown): value is SceneId {
  return typeof value === 'string' && value in SCENES
}

export function getScene(id: string | null | undefined): SceneProfile {
  if (isSceneId(id)) return SCENES[id]
  return SCENES.meeting
}

export function sceneSettingsPatch(id: SceneId) {
  const scene = SCENES[id]
  return {
    active_scene: id,
    ...scene.settings,
  }
}

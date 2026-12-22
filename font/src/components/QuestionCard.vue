<script setup lang="ts">
import { computed, ref } from 'vue'
import type { Question } from '../lib/api'
import { assetUrl, missingOptions } from '../lib/api'
import ResponsePanel from './ResponsePanel.vue'
const props = defineProps<{ question: Question; origin: string; detail?: boolean }>()
const structuredOptions = computed(() => (props.question.option_items ?? []).filter(item => item.blocks.some(block => block.type === 'image' || (block.text && !(props.question.question_text ?? '').includes(block.text)))))
const images = computed(() => [...new Set([
  ...(props.question.stem_image_urls ?? props.question.image_urls ?? []),
  ...(props.question.grouped_option_image_refs ?? []).flatMap(ref => ref.image_urls ?? []),
  ...(props.detail ? props.question.explanation_image_urls ?? [] : []),
])])
defineEmits<{ open: [id: string] }>()
const failedImages = ref<string[]>([])
function safeImage(path: string, origin: string) { try { return assetUrl(path, origin) } catch { return '' } }
</script>
<template>
  <article class="question-card">
    <div class="row between"><span class="eyebrow">{{ question.number ? `题目 ${question.number}` : '题目' }}</span><div class="row"><span v-if="question.score !== undefined" class="score">RRF {{ question.score }}</span><span v-if="question.rerank_score !== undefined" class="score">重排分 {{ question.rerank_score }}</span></div></div>
    <p class="question-text">{{ question.question_text || '未提供题干' }}</p>
    <div v-if="!question.option_items?.length && missingOptions(question).length" class="options"><p v-for="[key, value] in missingOptions(question)" :key="key"><b>{{ key }}</b>{{ value }}</p></div>
    <template v-for="(path, index) in images" :key="path">
      <p v-if="!safeImage(path, origin) || failedImages.includes(path)" class="notice warning">图片 {{ index + 1 }} 无法加载，请检查图片权限与后端服务。</p>
      <img v-else class="question-image" :src="safeImage(path, origin)" :alt="`题目配图 ${index + 1}`" loading="lazy" @error="failedImages.push(path)" />
    </template>
    <div class="structured-options"><section v-for="item in structuredOptions" :key="item.option_id" class="option-block"><b>{{ item.label }}</b><template v-for="(block, index) in item.blocks" :key="index"><p v-if="block.type === 'text' && !(question.question_text ?? '').includes(block.text ?? '')">{{ block.text }}</p><template v-if="block.type === 'image' && block.url"><img v-if="safeImage(block.url, origin) && !failedImages.includes(block.url)" class="question-image" :src="safeImage(block.url, origin)" :alt="`选项 ${item.label} 配图`" @error="failedImages.push(block.url)" /><p v-else class="notice warning">选项图片无法加载，请检查后端权限。</p></template></template></section></div>
    <p v-if="question.grouped_option_image_refs?.length" class="help">选项合成图保留为整图，请结合标注查看，不推断各选项位置。</p>
    <p v-if="detail && question.explanation" class="question-text">解析：{{ question.explanation }}</p>
    <div v-if="detail && question.answer != null" class="notice">参考答案：{{ question.answer }}</div>
    <details v-if="detail && question.raw_text" class="raw-text"><summary>来源原文 / 解析</summary><p class="question-text">{{ question.raw_text }}</p></details>
    <div class="row between question-footer"><span>来源页 {{ question.source_pages?.join('、') || '未提供' }}</span><button v-if="!detail" class="text-button" @click="$emit('open', question.question_id)">查看详情 →</button></div>
    <code class="question-id">{{ question.question_id }}</code>
    <ResponsePanel v-if="detail" :value="question" />
  </article>
</template>

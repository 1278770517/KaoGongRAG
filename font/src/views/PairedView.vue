<script setup lang="ts">
import { ref, watch } from 'vue'
import { ApiError, request } from '../lib/api'
import CategoryFilter from '../components/CategoryFilter.vue'
import { pairedForm } from '../lib/paired'
import ResponsePanel from '../components/ResponsePanel.vue'
const props = defineProps<{ origin: string }>()
const emit = defineEmits<{ busy: [value: boolean] }>()
const questions = ref<File | null>(null); const answers = ref<File | null>(null)
const busy = ref(false); const retry = ref(false); const error = ref(''); const errorBody = ref<unknown>(null)
interface Result { status: string; parents?: number; chunks?: number; assets?: number; issues?: unknown[] }
const result = ref<Result | null>(null)
const scope = ref<Record<string, string>>({}); const categoriesLoading = ref(false)
watch(scope, () => { result.value = null; retry.value = false; error.value = ''; errorBody.value = null })
function choose(event: Event, role: string) {
  const file = (event.target as HTMLInputElement).files?.[0] ?? null
  error.value = ''; result.value = null; retry.value = false; errorBody.value = null
  const valid = file && file.name.toLowerCase().endsWith('.pdf') && file.size > 0 && file.size <= 100 * 1024 * 1024
  if (role === 'questions') questions.value = valid ? file : null
  else answers.value = valid ? file : null
  if (file && !valid) error.value = '每册必须是非空 PDF，且不超过 100 MiB。'
}
async function submit() {
  if (!questions.value || !answers.value || busy.value || categoriesLoading.value || !scope.value.category_parent_id) return
  busy.value = true; emit('busy', true); error.value = ''; errorBody.value = null; result.value = null
  const form = pairedForm(questions.value, answers.value, retry.value, scope.value)
  try { result.value = await request<Result>(props.origin, '/imports/paired', form, 1_860_000) }
  catch (e) { error.value = e instanceof Error ? e.message : String(e); errorBody.value = e instanceof ApiError ? e.body : null; if (e instanceof ApiError && e.status === 422) { if (e.message.includes('category_scope_mismatch')) error.value = 'PDF 专项标题与所选分类不一致，请重新选择分类。\n' + e.message; else if (e.message.includes('invalid_category_scope')) error.value = '父子分类组合无效，请重新选择分类或刷新分类目录。' } }
  finally { busy.value = false; emit('busy', false) }
}
</script>
<template><div class="section-intro"><div><span class="eyebrow blue">PAIRED IMPORT</span><h1>题册与解析册，一次配对入库。</h1><p>选择行测分类后配对导入。图形推理与逻辑填空已有样本验证，其他版式请关注待审核项。</p></div></div><section class="panel search-panel"><CategoryFilter :origin="origin" :disabled="busy" exam-only="xingce" @change="scope = $event" @loading="categoriesLoading = $event" /><p class="help">可只选一级分类；二级分类为空时仅提交父类。PDF 需有可提取文本层和可识别版面。</p><div class="paired-files"><label class="field-label">题目册 PDF<input type="file" accept=".pdf,application/pdf" :disabled="busy" @change="choose($event, 'questions')" /></label><label class="field-label">答案解析册 PDF<input type="file" accept=".pdf,application/pdf" :disabled="busy" @change="choose($event, 'answers')" /></label></div><p class="help">此操作会上传两册并直接执行配对、分块与索引；入库后仍需审核，不会自动发布。</p><div class="search-controls"><label class="checkbox-label"><input v-model="retry" type="checkbox" :disabled="busy" />明确重试同一批次的失败任务</label><button class="button primary" :disabled="busy || categoriesLoading || !scope.category_parent_id || !questions || !answers" @click="submit">{{ busy ? '上传、配对与索引中…' : '上传双册并入库' }}</button></div><p v-if="busy" class="notice" role="status">正在等待后端处理，请保持页面打开。超时不代表服务端停止，不会自动重试。</p></section><div v-if="error" class="notice error" role="alert">{{ error }}<ResponsePanel :value="errorBody" /></div><section v-if="result" class="panel index-result"><h2>{{ result.status === 'completed' ? '双册入库完成' : `处理状态：${result.status}` }}</h2><p v-if="result.status === 'needs_review'" class="notice warning">未生成可索引分块，请查看待审核问题。</p><p v-else-if="result.status !== 'completed'" class="notice warning">本批次尚未成功完成，不会自动重复提交。</p><div class="metric-row"><div><strong>{{ result.parents ?? 0 }}</strong><span>本批题目</span></div><div><strong>{{ result.chunks ?? 0 }}</strong><span>本批分块</span></div><div><strong>{{ result.assets ?? 0 }}</strong><span>图片关联</span></div></div><p v-if="result.issues?.length" class="notice warning">存在 {{ result.issues.length }} 项待审核问题，请展开查看。</p><ResponsePanel :value="result.issues" title="配对问题与待审核项" /><ResponsePanel :value="result" /></section></template>

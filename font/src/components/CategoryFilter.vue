<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { request } from '../lib/api'
const props = defineProps<{ origin: string; disabled: boolean; examOnly?: string }>()
const emit = defineEmits<{ change: [scope: Record<string, string>]; loading: [value: boolean] }>()
interface Node { id: string; name: string }
interface Parent extends Node { children: Node[] }
const exams = ref<(Node & { parents: Parent[] })[]>([])
const exam = ref(''); const parent = ref(''); const child = ref(''); const error = ref(''); const loading = ref(false)
const parents = computed(() => exams.value.find(e => e.id === exam.value)?.parents ?? [])
const children = computed(() => parents.value.find(p => p.id === parent.value)?.children ?? [])
function publish() { emit('change', exam.value ? { exam_category: exam.value, category_parent_id: parent.value, ...(child.value ? { category_child_id: child.value } : {}) } : {}) }
watch(exam, () => { parent.value = parents.value[0]?.id ?? ''; child.value = ''; publish() })
watch(parent, () => { child.value = ''; publish() })
watch(child, publish)
async function load() {
  loading.value = true; emit('loading', true); error.value = ''
  try {
    exams.value = (await request<{ exams: (Node & { parents: Parent[] })[] }>(props.origin, '/categories', undefined, 12000)).exams
    if (props.examOnly) {
      if (!exams.value.find(e => e.id === props.examOnly)?.parents.length) throw new Error('后端未返回可选的行测分类')
      exam.value = props.examOnly
      parent.value = parents.value[0]?.id ?? ''
      child.value = ''; publish()
    }
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e)
    if (props.examOnly) { exam.value = ''; parent.value = ''; child.value = ''; emit('change', {}) }
  } finally { loading.value = false; emit('loading', false) }
}
onMounted(load)
</script>
<template><div class="category-filter"><label>考试域<select v-model="exam" :disabled="disabled || loading || !!examOnly"><option v-if="!examOnly" value="">默认公基索引</option><option v-for="item in exams.filter(e => !examOnly || e.id === examOnly)" :key="item.id" :value="item.id">{{ item.name }}</option></select></label><label v-if="exam">一级分类<select v-model="parent" :disabled="disabled || loading"><option v-for="item in parents" :key="item.id" :value="item.id">{{ item.name }}</option></select></label><label v-if="children.length">二级分类<select v-model="child" :disabled="disabled || loading"><option value="">全部子类</option><option v-for="item in children" :key="item.id" :value="item.id">{{ item.name }}</option></select></label></div><p v-if="error" class="notice warning" role="alert">分类目录未加载：{{ error }} <button class="text-button" type="button" :disabled="disabled || loading" @click="load">重试目录</button> {{ examOnly ? '请加载分类后再提交双册。' : '默认公基查询仍可使用。' }}</p></template>

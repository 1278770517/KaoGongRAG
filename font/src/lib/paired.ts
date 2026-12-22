export function pairedForm(question: File, answer: File, retry: boolean, scope: Record<string, string>): FormData {
  if (!scope.category_parent_id) throw new Error('请先选择行测分类')
  const form = new FormData()
  form.append('question_file', question)
  form.append('answer_file', answer)
  form.append('retry_failed', String(retry))
  form.append('category_parent_id', scope.category_parent_id)
  if (scope.category_child_id) form.append('category_child_id', scope.category_child_id)
  return form
}

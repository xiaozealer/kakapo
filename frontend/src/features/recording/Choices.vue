<script setup lang="ts">
import { edit } from './controller'
defineProps<{
  field: string
  values: (string | number)[]
  labels?: string[]
  current?: string | number
  label: string
}>()
</script>
<template>
  <span class="segctl" role="group" :aria-label="label"
    ><button
      v-for="(v, i) in values"
      :key="v"
      type="button"
      :aria-pressed="current === v"
      @click="edit.set(field, v)"
    >
      {{ labels?.[i] ?? v }}
    </button></span
  >
</template>

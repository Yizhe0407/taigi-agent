<script setup lang="ts">
import { RouterView } from "vue-router"
</script>

<template>
  <div class="relative w-screen h-screen font-tc antialiased overflow-hidden">
    <RouterView v-slot="{ Component }">
      <component :is="Component" class="w-full h-full" />
    </RouterView>
  </div>
</template>

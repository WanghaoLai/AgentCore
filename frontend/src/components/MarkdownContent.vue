<script setup lang="ts">
import { computed } from "vue";
import MarkdownIt from "markdown-it";
import DOMPurify from "dompurify";
const props = defineProps<{ content: string }>();
const md = new MarkdownIt({ html: false, linkify: true, breaks: true });
// Avoid automatic third-party requests from model-generated Markdown images.
md.renderer.rules.image = (tokens, index) =>
  md.utils.escapeHtml(tokens[index]?.content || "图片");
const original = md.renderer.rules.link_open;
md.renderer.rules.link_open = (tokens, idx, options, env, self) => {
  tokens[idx]!.attrSet("target", "_blank");
  tokens[idx]!.attrSet("rel", "noopener noreferrer");
  return original
    ? original(tokens, idx, options, env, self)
    : self.renderToken(tokens, idx, options);
};
const rendered = computed(() =>
  DOMPurify.sanitize(md.render(props.content), {
    ADD_ATTR: ["target", "rel"],
    FORBID_TAGS: ["img", "iframe", "video", "audio", "object", "embed"],
  }),
);
</script>
<template><div class="markdown-content" v-html="rendered"></div></template>

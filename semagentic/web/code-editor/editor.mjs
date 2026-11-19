import { defaultKeymap, history, historyKeymap } from "@codemirror/commands";
import { markdown } from "@codemirror/lang-markdown";
import { pythonLanguage } from "@codemirror/lang-python";
import { HighlightStyle, indentOnInput, syntaxHighlighting } from "@codemirror/language";
import { Compartment, EditorState } from "@codemirror/state";
import { EditorView, keymap, lineNumbers } from "@codemirror/view";
import { tags } from "@lezer/highlight";

const markdownLanguage = markdown({
  codeLanguages: (info) => /^(py|python)$/i.test(info.trim().split(/\s/, 1)[0]) ? pythonLanguage : null,
  completeHTMLTags: false,
});

const colors = syntaxHighlighting(HighlightStyle.define([
  { tag: tags.keyword, color: "var(--code-keyword)" },
  { tag: [tags.string, tags.regexp], color: "var(--code-string)" },
  { tag: [tags.number, tags.bool, tags.atom], color: "var(--code-literal)" },
  { tag: tags.comment, color: "var(--code-comment)" },
  { tag: [tags.function(tags.variableName), tags.function(tags.propertyName), tags.definition(tags.variableName),
    tags.className, tags.link, tags.url], color: "var(--code-name)" },
  { tag: [tags.heading, tags.strong], color: "var(--code-keyword)", fontWeight: "bold" },
  { tag: tags.emphasis, fontStyle: "italic" },
  { tag: tags.monospace, color: "var(--code-string)" },
]));

function editability(readOnly) {
  return [
    EditorState.readOnly.of(readOnly),
    EditorView.editable.of(!readOnly),
    EditorView.contentAttributes.of(readOnly ? { "aria-readonly": "true", tabindex: "0" } : {}),
  ];
}

export function createCodeEditor(parent, { path, source, readOnly, onChange }) {
  const editing = new Compartment();
  const view = new EditorView({
    parent,
    doc: source,
    extensions: [
      path.endsWith(".md") ? markdownLanguage : pythonLanguage,
      colors, lineNumbers(), history(), indentOnInput(),
      keymap.of([...defaultKeymap, ...historyKeymap]),
      EditorState.tabSize.of(4),
      EditorView.contentAttributes.of({ "aria-labelledby": "codeFilename", spellcheck: "false" }),
      editing.of(editability(readOnly)),
      EditorView.updateListener.of((update) => {
        if (update.docChanged) onChange(update.state.doc.toString());
      }),
    ],
  });
  return {
    view,
    setReadOnly(value) {
      if (view.state.readOnly !== value) view.dispatch({ effects: editing.reconfigure(editability(value)) });
    },
  };
}

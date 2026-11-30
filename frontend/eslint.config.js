import js from "@eslint/js";
import tseslint from "typescript-eslint";

export default tseslint.config(
  { ignores: ["dist/", "node_modules/", ".test-dist/"] },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  {
    files: ["scripts/**/*.mjs"],
    languageOptions: {
      globals: {
        console: "readonly",
        process: "readonly",
        URL: "readonly",
      },
    },
  },
  {
    rules: {
      "no-restricted-syntax": [
        "error",
        {
          selector: "AssignmentExpression[left.property.name='innerHTML']",
          message: "innerHTML is banned; render text safely via React JSX.",
        },
        {
          selector: "JSXAttribute[name.name='dangerouslySetInnerHTML']",
          message: "dangerouslySetInnerHTML is banned; render text safely via React JSX.",
        },
        {
          selector: "Property[key.name='dangerouslySetInnerHTML']",
          message: "dangerouslySetInnerHTML is banned; render text safely via React JSX.",
        },
        {
          selector: "CallExpression[callee.name='eval']",
          message: "eval is banned.",
        },
        {
          selector: "NewExpression[callee.name='Function']",
          message: "new Function is banned.",
        },
        {
          selector: "CallExpression[callee.name='Function']",
          message: "Function() is banned.",
        },
      ],
      "@typescript-eslint/no-explicit-any": "error",
    },
  },
);

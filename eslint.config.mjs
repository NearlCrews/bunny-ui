import svelte from "eslint-plugin-svelte";
import ts from "typescript-eslint";

export default ts.config(
  { ignores: ["**/node_modules/**", "**/dist/**", "contracts/**"] },
  ...svelte.configs["flat/recommended"],
  {
    files: ["experiments/rendering/**/*.svelte", "apps/web/**/*.svelte"],
    languageOptions: {
      parserOptions: {
        parser: ts.parser,
        projectService: true,
        extraFileExtensions: [".svelte"],
      },
    },
    rules: {
      "@typescript-eslint/no-floating-promises": "error",
    },
    plugins: { "@typescript-eslint": ts.plugin },
  },
  {
    files: ["apps/web/**/*.ts"],
    languageOptions: { parser: ts.parser, parserOptions: { projectService: true } },
    plugins: { "@typescript-eslint": ts.plugin },
    rules: {
      "@typescript-eslint/no-floating-promises": "error",
      "@typescript-eslint/no-misused-promises": "error",
      "@typescript-eslint/await-thenable": "error",
      "@typescript-eslint/no-unnecessary-type-assertion": "error",
    },
  },
);

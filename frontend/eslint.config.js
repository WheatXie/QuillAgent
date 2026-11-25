// 前端静态检查。规则是硬约束：`./scripts/check.sh` 跑 `pnpm lint`，红了不算改完。
// 从 Arc / Extend UI 拷来的组件也是项目代码，同样受这里的规则约束。
import js from "@eslint/js";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";
import globals from "globals";
import tseslint from "typescript-eslint";

export default tseslint.config(
  { ignores: ["dist", "node_modules", "coverage"] },
  {
    files: ["**/*.{ts,tsx}"],
    extends: [
      js.configs.recommended,
      ...tseslint.configs.recommendedTypeChecked,
      reactHooks.configs.flat.recommended,
    ],
    languageOptions: {
      ecmaVersion: 2023,
      globals: globals.browser,
      // projectService 用 tsconfig 里有包含的文件做类型感知检查；没包含的报错说明 tsconfig 漏了文件
      parserOptions: { projectService: true, tsconfigRootDir: import.meta.dirname },
    },
    plugins: { "react-refresh": reactRefresh },
    rules: {
      // 类型显式：类型只在类型位置用，出现 any 就是漏了契约
      "@typescript-eslint/no-explicit-any": "error",
      "@typescript-eslint/consistent-type-imports": ["error", { fixStyle: "inline-type-imports" }],
      "@typescript-eslint/no-unused-vars": ["error", { argsIgnorePattern: "^_" }],
      "@typescript-eslint/no-floating-promises": "error",
      "@typescript-eslint/await-thenable": "error",
      "@typescript-eslint/no-misused-promises": "error",
      "@typescript-eslint/require-await": "error",
      "@typescript-eslint/switch-exhaustiveness-check": "error",

      // 基本卫生
      eqeqeq: ["error", "smart"],
      "prefer-const": "error",
      "no-var": "error",
      "no-param-reassign": "error",
      "no-console": ["error", { allow: ["warn", "error"] }],
      "no-debugger": "error",
      "no-alert": "error",

      // 一个文件只导出组件，热更新才不会整页刷新
      "react-refresh/only-export-components": ["error", { allowConstantExport: true }],

      // 空 catch 与空函数体都要说明意图，注释或抛错
      "no-empty": ["error", { allowEmptyCatch: false }],
    },
  },
  {
    // 从 Arc / Extend UI 注册表拷来的组件降三条规则，理由都出在上游的文件结构：
    //   only-export-components —— 上游把 variants、hook 与组件放进同一个文件
    //   set-state-in-effect —— 受控组件要把外部坐标同步进内部布局状态，只能走 effect
    //   refs —— 编译器把「渲染期调用了可能读 ref 的回调」当成读 ref，undo-toast 属于误报
    // 只降这三条：这些文件是我们自己维护的，其余规则照旧报错
    files: ["src/components/arc/**", "src/components/extend/**", "src/components/ui/**"],
    rules: {
      "react-refresh/only-export-components": "warn",
      "react-hooks/set-state-in-effect": "warn",
      "react-hooks/refs": "warn",
    },
  },
  {
    // 配置文件与脚本在 Node 里跑
    files: ["*.config.{ts,js}", "eslint.config.js"],
    languageOptions: { globals: globals.node },
  },
);

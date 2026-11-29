import js from "@eslint/js";

// ESLint's recommended rules (real errors: undefined names, unreachable code,
// unused variables...) instead of every rule ESLint has. See DECISIONS.md.
export default [
    js.configs.recommended,
    {
        files: ["**/*.js"],
        languageOptions: {
            ecmaVersion: 2022,
            sourceType: "module",
            globals: {
                // provided by Odoo's web.chartjs_lib bundle
                Chart: "readonly",
            },
        },
        rules: {
            radix: "error",
        },
    },
];

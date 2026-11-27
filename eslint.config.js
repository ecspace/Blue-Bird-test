import js from "@eslint/js";

export default [
    js.configs.all,
    {
        files: ["**/*.js"],
        languageOptions: {
            ecmaVersion: 2022,
            sourceType: "module",
        },
        rules: {
            "capitalized-comments": "error",
            "id-length": ["error", { min: 4 }],
            "max-lines-per-function": ["error", 10],
            "max-statements": ["error", 4],
            "no-magic-numbers": "error",
        },
    },
];

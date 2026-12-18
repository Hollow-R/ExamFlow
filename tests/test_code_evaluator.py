import subprocess
import unittest
from unittest.mock import patch

from examflow.code_evaluator import infer_complexities, compile_and_run


class CodeEvaluatorTests(unittest.TestCase):
    def test_infers_linear_and_constant_complexities(self):
        linear = """
        int sum(int n) {
            int total = 0;
            for (int i = 0; i < n; i++) total += i;
            return total;
        }
        """
        constant = "int answer(void) { return 42; }"
        square = """
        int pair(int n) {
            int total = 0;
            for (int i = 0; i < n; i++) {
                for (int j = 0; j < n; j++) total++;
            }
            return total;
        }
        """

        self.assertEqual(infer_complexities(linear)[0], "O(n)")
        self.assertEqual(infer_complexities(constant), ("O(1)", "O(1)"))
        self.assertEqual(infer_complexities(square)[0], "O(n^2)")

    def test_infers_dynamic_memory_growth_and_ignores_fixed_allocation(self):
        source = "int main(void) { int *a = malloc(n * sizeof(int)); free(a); return 0; }"
        self.assertEqual(infer_complexities(source)[1], "O(n)")
        fixed = "int main(void) { int *a = malloc(100 * sizeof(int)); free(a); return 0; }"
        self.assertEqual(infer_complexities(fixed)[1], "O(1)")
        matrix = "int main(void) { int a[n][n]; return a[0][0]; }"
        self.assertEqual(infer_complexities(matrix)[1], "O(n^2)")

    def test_distinguishes_nested_sequential_and_logarithmic_loops(self):
        fixed_bound = """
        int f(void) {
            for (int i = 0; i < 10; i++) {}
            return 0;
        }
        """
        nested = """
        int f(int n) {
            for (int i = 0; i < n; i++)
                for (int j = 0; j < n; j++) {}
            return 0;
        }
        """
        sequential = """
        int f(int n) {
            for (int i = 0; i < n; i++) {}
            for (int j = 0; j < n; j++) {}
            return 0;
        }
        """
        n_log_n = """
        int f(int n) {
            for (int i = 0; i < n; i++)
                for (int j = 1; j < n; j *= 2) {}
            return 0;
        }
        """
        self.assertEqual(infer_complexities(fixed_bound)[0], "O(1)")
        self.assertEqual(infer_complexities(nested)[0], "O(n^2)")
        self.assertEqual(infer_complexities(sequential)[0], "O(n)")
        self.assertEqual(infer_complexities(n_log_n)[0], "O(n log n)")

    def test_infers_recursion_and_ignores_loops_in_comments(self):
        linear_recursion = """
        int sum(int n) {
            if (n <= 0) return 0;
            return n + sum(n - 1);
        }
        """
        logarithmic_recursion = """
        int search(int n) {
            if (n <= 1) return 0;
            return search(n / 2);
        }
        """
        source_with_comment = "int main(void) { /* for(i=0;i<n;i++) */ return 0; }"
        self.assertEqual(infer_complexities(linear_recursion), ("O(n)", "O(n)"))
        self.assertEqual(infer_complexities(logarithmic_recursion), ("O(log n)", "O(log n)"))
        self.assertEqual(infer_complexities(source_with_comment), ("O(1)", "O(1)"))

    def test_complexity_analysis_is_available_without_a_compiler(self):
        source = """
        int main(void) {
            for (int i = 0; i < n; i++) {}
            return 0;
        }
        """
        with patch("examflow.code_evaluator.shutil.which", return_value=None):
            result = compile_and_run(source, [])
        self.assertFalse(result["compile_success"])
        self.assertEqual(result["time_complexity"], "O(n)")
        self.assertEqual(result["space_complexity"], "O(1)")

    def test_compile_errors_keep_static_complexity_analysis(self):
        source = """
        int main(void) {
            for (int i = 0; i < n; i++) {}
            return 0;
        }
        """
        compile_error = subprocess.CompletedProcess(
            ["gcc"], 1, stdout=b"", stderr=b"syntax error"
        )
        with patch("examflow.code_evaluator.shutil.which", return_value="gcc"):
            with patch(
                "examflow.code_evaluator.subprocess.run",
                return_value=compile_error,
            ):
                result = compile_and_run(source, [])
        self.assertFalse(result["compile_success"])
        self.assertEqual(result["time_complexity"], "O(n)")
        self.assertEqual(result["space_complexity"], "O(1)")

    def test_only_visible_test_details_are_separated_from_hidden_tests(self):
        def fake_run(command, **kwargs):
            if command[0] == "gcc":
                return subprocess.CompletedProcess(command, 0, b"", b"")
            return subprocess.CompletedProcess(
                command, 0, kwargs["input"] + "!", ""
            )

        with patch("examflow.code_evaluator.shutil.which", return_value="gcc"):
            with patch(
                "examflow.code_evaluator.subprocess.run",
                side_effect=fake_run,
            ):
                result = compile_and_run(
                    "int main(void) { return 0; }",
                    [
                        {
                            "input_text": "visible",
                            "expected_output": "visible!",
                            "timeout_ms": 2000,
                        },
                        {
                            "input_text": "hidden",
                            "expected_output": "hidden!",
                            "timeout_ms": 2000,
                            "is_hidden": True,
                        },
                    ],
                )
        self.assertEqual(result["test_passed"], 2)
        self.assertEqual(len(result["visible_test_results"]), 1)
        self.assertEqual(result["visible_test_results"][0]["position"], 1)
        self.assertEqual(result["hidden_test_passed"], 1)
        self.assertEqual(result["hidden_test_total"], 1)

    def test_compiles_and_runs_test_cases_when_gcc_is_available(self):
        source = """
        #include <stdio.h>
        int main(void) {
            int value;
            if (scanf("%d", &value) != 1) return 1;
            printf("%d", value * 2);
            return 0;
        }
        """
        result = compile_and_run(
            source,
            [
                {"input_text": "3\n", "expected_output": "6", "timeout_ms": 2000},
                {"input_text": "10\n", "expected_output": "20", "timeout_ms": 2000},
            ],
        )
        if "GCC veya Clang" in result["compile_output"]:
            self.skipTest("GCC/Clang is not installed")
        self.assertTrue(result["compile_success"])
        self.assertEqual(result["test_passed"], 2)
        self.assertEqual(result["test_total"], 2)

    def test_rejects_process_execution_helpers(self):
        result = compile_and_run(
            '#include <stdlib.h>\nint main(void) { system("calc"); return 0; }',
            [],
        )
        self.assertFalse(result["compile_success"])
        self.assertIn("system", result["compile_output"])


if __name__ == "__main__":
    unittest.main()

"""The compute tool: universal math and physics in one safe call."""

from __future__ import annotations

import sys
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.tools.builtin import Compute  # noqa: E402

try:
    import scipy  # noqa: F401,E402

    _HAS_SCIPY = True
except ImportError:
    _HAS_SCIPY = False


def run(expr: str) -> str:
    return Compute().run(expression=expr)


class Numeric(unittest.TestCase):
    def test_plain_arithmetic(self):
        self.assertEqual(run("1 + 1"), "2")

    def test_integers_stay_exact(self):
        self.assertEqual(run("2 ** 100"), "1267650600228229401496703205376")

    def test_float_is_ieee(self):
        """The description must not promise an exactness floats lack."""
        self.assertNotEqual(run("0.1 + 0.2"), "0.3")

    def test_math_function(self):
        self.assertEqual(run("sqrt(2)"), "sqrt(2)")

    def test_trig_is_exact_not_approximate(self):
        self.assertEqual(run("sin(pi / 2)"), "1")

    def test_factorial(self):
        self.assertEqual(run("factorial(5)"), "120")

    def test_evalf_gives_digits_on_demand(self):
        self.assertTrue(run("N(pi, 10)").startswith("3.14159265"))


class Symbolic(unittest.TestCase):
    """Bare names become symbols, so there is no declaration step."""

    def test_diff(self):
        self.assertEqual(run("diff(sin(x), x)"), "cos(x)")

    def test_integrate(self):
        self.assertEqual(run("integrate(x**2, x)"), "x**3/3")

    def test_solve(self):
        self.assertEqual(run("solve(x**2 - 4, x)"), "[-2, 2]")

    def test_quadratic_formula_needs_bare_c_as_a_symbol(self):
        """The regression that ruled out bare-letter constants."""
        out = run("solve(a*x**2 + b*x + c, x)")
        self.assertIn("sqrt", out)
        self.assertIn("4*a*c", out)

    def test_matrix_determinant_in_functional_form(self):
        self.assertEqual(run("det(Matrix([[1, 2], [3, 4]]))"), "-2")

    def test_limit(self):
        self.assertEqual(run("limit(sin(x)/x, x, 0)"), "1")

    def test_an_ode_can_be_written_the_way_odes_are_written(self):
        """f(x) is how every textbook writes an ODE, so a bare `f` that is
        called has to be an undefined Function and not a plain Symbol."""
        self.assertEqual(
            run("dsolve(Derivative(f(x), x) - f(x), f(x))"),
            "Eq(f(x), C1*exp(x))",
        )

    def test_eigenvalues_have_a_functional_spelling(self):
        """Only Matrix.eigenvals() exists in sympy, and methods are rejected by
        construction."""
        self.assertEqual(
            run("eigenvals(Matrix([[2, 0], [0, 3]]))"), "{2: 1, 3: 1}"
        )

    def test_matrix_inverse_has_one_too(self):
        self.assertEqual(
            run("inv(Matrix([[2, 0], [0, 4]]))"),
            "Matrix([[1/2, 0], [0, 1/4]])",
        )


class Algorithms(unittest.TestCase):
    """Cost analysis and the number theory algorithms live on."""

    def test_a_recurrence_solves_in_closed_form(self):
        """T(n) = 2T(n-1) + 1 is the cost of a naive divide-and-conquer; the
        closed form is what says it is exponential."""
        self.assertEqual(
            run("rsolve(f(n) - 2*f(n-1) - 1, f(n))"), "2**n*C0 - 1"
        )

    def test_big_o_keeps_the_dominant_term(self):
        self.assertEqual(run("O(n**2 + n*log(n) + n)"), "O(n*(log(n) + 1))")

    def test_chinese_remainder(self):
        """Crt lives in sympy.ntheory.modular, not the top level."""
        self.assertEqual(run("crt([3, 5, 7], [2, 3, 2])"), "(23, 105)")

    def test_extended_euclid(self):
        self.assertTrue(run("gcdext(240, 46)").startswith("("))

    def test_integer_square_root(self):
        """Isqrt is exact where sqrt would hand back a float."""
        self.assertEqual(run("isqrt(123456789)"), "11111")

    def test_integer_nth_root(self):
        self.assertEqual(run("integer_nthroot(27, 3)"), "(3, True)")

    def test_modular_inverse(self):
        self.assertEqual(run("mod_inverse(3, 11)"), "4")

    def test_fibonacci_is_exact_at_any_size(self):
        self.assertEqual(run("fibonacci(100)"), "354224848179261915075")


class MachineLearning(unittest.TestCase):
    """Gradients, Hessians and expectations, done exactly."""

    def test_the_sigmoid_derivative(self):
        self.assertEqual(
            run("diff(1/(1 + exp(-x)), x)"), "exp(-x)/(1 + exp(-x))**2"
        )

    def test_a_hessian_for_a_second_order_method(self):
        self.assertEqual(
            run("hessian(x**2*y + y**3, (x, y))"),
            "Matrix([[2*y, 2*x], [2*x, 6*y]])",
        )

    def test_a_jacobian_has_a_free_function_spelling(self):
        """Matrix.jacobian is method-only in sympy, and methods are rejected by
        construction."""
        self.assertEqual(
            run("jacobian(Matrix([x**2 + y**2]), Matrix([x, y]))"),
            "Matrix([[2*x, 2*y]])",
        )

    def test_cross_entropy_gradient(self):
        """The derivative of -log(p) is what backprop actually multiplies."""
        self.assertEqual(run("diff(-log(p), p)"), "-1/p")

    def test_softmax_differentiates(self):
        out = run("simplify(diff(exp(x)/(exp(x) + exp(y)), x))")
        self.assertIn("exp(x + y)", out)

    def test_expectation_of_a_normal(self):
        """sympy.stats is a separate module and is not re-exported."""
        self.assertEqual(run('expectation(Normal("Z", 0, 1)**2)'), "1")

    def test_eulers_number_survives_the_stats_import(self):
        self.assertEqual(run("E"), "E")
        self.assertEqual(run("log(E)"), "1")

    def test_variance_of_a_normal(self):
        self.assertEqual(run('variance(Normal("Z", 0, 1))'), "1")

    def test_a_probability(self):
        self.assertEqual(run('P(Normal("Z", 0, 1) > 0)'), "1/2")


class Equivalence(unittest.TestCase):
    """Deciding whether two expressions are the same answer."""

    def test_two_spellings_of_one_expression_are_equal(self):
        self.assertEqual(run("equals((x + 1)**2, x**2 + 2*x + 1)"), "True")

    def test_a_trig_identity_is_recognised(self):
        self.assertEqual(run("equals(sin(x)**2, 1 - cos(x)**2)"), "True")

    def test_unequal_expressions_are_not_equal(self):
        self.assertEqual(run("equals(x**2, x**3)"), "False")

    def test_a_float_can_be_recovered_as_an_exact_value(self):
        self.assertEqual(run("nsimplify(0.333333333333333)"), "1/3")


class MultiStep(unittest.TestCase):
    """A derivation is several steps, and retyping the earlier ones is how it
    goes wrong."""

    def test_the_last_line_is_the_answer(self):
        self.assertEqual(run("a = 2\nb = 3\na * b"), "6")

    def test_a_name_carries_between_lines(self):
        self.assertEqual(run("M = Matrix([[1, 2], [3, 4]])\ndet(M)"), "-2")

    def test_a_real_derivation(self):
        """Define, differentiate, solve."""
        script = "f = x**3 - 3*x\ncritical = solve(diff(f, x), x)\ncritical"
        self.assertEqual(run(script), "[-1, 1]")

    def test_semicolons_work_too(self):
        self.assertEqual(run("a = 5; a**2"), "25")

    def test_a_script_of_one_line_is_unchanged(self):
        self.assertEqual(run("1 + 1"), "2")

    def test_a_script_ending_in_an_assignment_says_so(self):
        """Silence would read as a broken tool."""
        self.assertTrue(run("a = 2\nb = 3").startswith("error"))

    def test_names_do_not_survive_the_call(self):
        run("leaked = 99\nleaked")
        self.assertEqual(run("leaked"), "leaked")

    def test_a_banned_name_is_still_banned_in_a_script(self):
        self.assertTrue(run("a = 1\nsympify('1+1')").startswith("error"))

    def test_attribute_access_is_still_refused_in_a_script(self):
        self.assertTrue(run("a = 1\na.__class__").startswith("error"))

    def test_an_assignment_cannot_overwrite_a_dunder(self):
        self.assertTrue(run("__import__ = 1\n2").startswith("error"))

    def test_a_script_cannot_redefine_a_known_function(self):
        """`pi = 3` silently poisoning every later line is the kind of wrong
        answer nobody checks for."""
        for bad in ("pi = 3\npi", "sqrt = 1\nsqrt", "det = 1\ndet"):
            with self.subTest(source=bad):
                out = run(bad)
                self.assertTrue(out.startswith("error"), out)
                self.assertIn("already", out)

    def test_a_name_that_is_not_taken_is_fine(self):
        self.assertEqual(run("my_result = 2 + 2\nmy_result"), "4")

    def test_a_script_cannot_smuggle_a_statement(self):
        """Import, def, for, while and friends are not in the grammar."""
        for bad in (
            "import os\n1",
            "def f(): pass\n1",
            "for i in (1,2): pass\n1",
            "while True: pass\n1",
            "with open('x') as f: pass\n1",
            "assert False\n1",
            "del x\n1",
            "class C: pass\n1",
        ):
            with self.subTest(source=bad):
                self.assertTrue(run(bad).startswith("error"))


class PhysicsConstants(unittest.TestCase):
    """The constants are a frozen table, `tools/constants.py`, not scipy."""

    def test_speed_of_light_is_namespaced(self):
        self.assertTrue(run("const_c").startswith("299792458"))

    def test_gravitational_constant(self):
        self.assertTrue(run("const_G").startswith("6.674"))

    def test_the_constants_need_no_scipy(self):
        """With scipy unimportable, every const_ name still answers."""
        import yvsai.tools.builtin as builtin

        builtin._compute_names = None
        blocked = {"scipy": None, "scipy.constants": None}
        try:
            with mock.patch.dict(sys.modules, blocked):
                self.assertTrue(run("const_c").startswith("299792458"))
                self.assertTrue(run("const_hbar").startswith("1.054"))
        finally:
            builtin._compute_names = None

    @unittest.skipUnless(_HAS_SCIPY, "the control needs the source, scipy")
    def test_the_table_matches_the_scipy_it_was_frozen_from(self):
        """Every numeric name scipy.constants exposes, the same value."""
        from scipy import constants as src

        from yvsai.tools.constants import CONSTANTS

        theirs = {
            n: getattr(src, n)
            for n in dir(src)
            if not n.startswith("_")
            and isinstance(getattr(src, n), (int, float))
        }
        self.assertEqual(set(CONSTANTS), set(theirs))
        for n, v in theirs.items():
            self.assertEqual(CONSTANTS[n], v, n)

    def test_a_bare_letter_is_never_shadowed(self):
        """`c` alone is a symbol, not 299792458."""
        self.assertEqual(run("c"), "c")


class Security(unittest.TestCase):
    """Every known AST-sandbox escape, rejected by construction."""

    def reject(self, expr: str):
        out = run(expr)
        self.assertTrue(
            out.startswith("error"), f"{expr!r} was allowed, returned {out!r}"
        )

    def test_rejects_attribute_walk(self):
        self.reject("().__class__")

    def test_rejects_the_semantic_kernel_gadget(self):
        self.reject(
            "[[[().__class__.__base__.__subclasses__][0]()[122]"
            ".load_module][0]('os').system][0]('id')"
        )

    def test_rejects_subscript_call(self):
        self.reject("[sqrt][0](2)")

    def test_rejects_dunder_on_an_allowed_name(self):
        self.reject("sqrt.__globals__")

    def test_rejects_import(self):
        self.reject("__import__('os')")

    def test_rejects_lambda(self):
        self.reject("(lambda: 1)()")

    def test_rejects_comprehension(self):
        self.reject("[i for i in (1, 2)]")

    def test_rejects_walrus(self):
        self.reject("(z := 1)")

    def test_rejects_fstring(self):
        self.reject("f'{sqrt}'")

    def test_rejects_sympify_the_eval_backdoor(self):
        """sympify() calls eval()."""
        self.reject("sympify('1+1')")

    def test_a_string_literal_cannot_reach_sympify_through_any_function(
        self,
    ):
        """Banning sympify by NAME left every function that calls it."""
        for bad in (
            "simplify(\"__import__('os').getpid()\")",
            "expand('__import__(\"os\").getpid()')",
            "N('1+1')",
            "Matrix('[[1,2],[3,4]]')",
            "x = '1+1'\nsimplify(x)",
            "b'1+1'",
        ):
            with self.subTest(source=bad):
                out = run(bad)
                self.assertTrue(
                    out.startswith("error"),
                    f"{bad!r} was allowed, returned {out!r}",
                )
                self.assertNotIn("getpid", out.lower())

    def test_a_quoted_name_is_a_symbol_not_a_string(self):
        """The control: a quoted NAME still works, as the Symbol it names."""
        self.assertEqual(run('simplify("x")'), "x")
        self.assertEqual(run('expand("y")'), "y")

    def test_rejects_a_digit_bomb(self):
        """10109 allocates for minutes before anything can stop it."""
        self.reject("10 ** 10 ** 9")


class Guidance(unittest.TestCase):
    """An error that only says no costs a whole turn."""

    def test_caret_is_read_as_a_power(self):
        """`^` is xor in Python and exponent everywhere else in maths."""
        self.assertEqual(run("x^2"), "x**2")

    def test_a_method_call_names_the_free_function(self):
        out = run("Matrix([[1, 2], [3, 4]]).det()")
        self.assertTrue(out.startswith("error"))
        self.assertIn("det(", out)

    def test_an_unknown_name_suggests_the_real_one(self):
        self.assertIn("integrate", run("integral(x**2, x)"))

    def test_a_misspelling_suggests_by_similarity(self):
        self.assertIn("sqrt", run("sqr(4)"))

    def test_a_ratio_of_integers_stays_exact(self):
        self.assertEqual(run("2/3"), "2/3")

    def test_a_decimal_point_still_means_float(self):
        """Rational applies to integer ratios only."""
        self.assertNotEqual(run("0.1 + 0.2"), "0.3")

    def test_the_description_warns_that_trig_is_radians(self):
        """sin(30) returns sin(30), not 0.5, and says nothing about why."""
        self.assertIn("radian", Compute().description.lower())


class Failure(unittest.TestCase):
    def test_an_unknown_name_is_an_error_not_a_silent_symbol(self):
        self.assertTrue(run("frobnicate(2)").startswith("error"))

    def test_syntax_error_is_reported(self):
        self.assertTrue(run("1 +").startswith("error"))

    def test_division_by_zero_is_reported(self):
        self.assertTrue(run("1/0").startswith("error"))


class View(unittest.TestCase):
    def test_shows_the_answer(self):
        v = Compute().view({"expression": "1+1"}, "2")
        self.assertEqual(v["kind"], "text")
        self.assertEqual(v["summary"], "2")

    def test_never_draws_a_summary_over_an_error(self):
        self.assertIsNone(Compute().view({"expression": "1/0"}, "error: x"))


class Naming(unittest.TestCase):
    def test_the_tool_is_called_compute(self):
        self.assertEqual(Compute().name, "compute")

    def test_calculate_is_gone_from_the_registry(self):
        from yvsai.tools.builtin import BUILTIN_TOOLS

        names = {t.name for t in BUILTIN_TOOLS}
        self.assertIn("compute", names)
        self.assertNotIn("calculate", names)


if __name__ == "__main__":
    unittest.main()

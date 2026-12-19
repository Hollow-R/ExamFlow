import unittest

from examflow.code_evaluator import _find_compiler, compile_and_run
from examflow.complexity_meter import infer_input_template

HEAD = "#include <stdio.h>\n#include <stdlib.h>\n#include <string.h>\n"
READ = "int n;scanf(\"%d\",&n);int*a=malloc(n*sizeof(int));for(int i=0;i<n;i++)scanf(\"%d\",&a[i]);"
READ_FIXED = READ.replace("int*a=malloc(n*sizeof(int));", "").replace("int n;", "static int a[70000];int n;")
MERGE = """void ms(int*a,int l,int r){if(l>=r)return;int m=(l+r)/2;ms(a,l,m);ms(a,m+1,r);
int*t=malloc((r-l+1)*sizeof(int));int i=l,j=m+1,k=0;
while(i<=m&&j<=r){if(a[i]<a[j])t[k++]=a[i++];else t[k++]=a[j++];}
while(i<=m)t[k++]=a[i++];while(j<=r)t[k++]=a[j++];
for(i=0;i<k;i++)a[l+i]=t[i];free(t);}
"""
QUICK = """void qs(int*a,int l,int r){if(l>=r)return;int p=a[r],i=l;
for(int j=l;j<r;j++)if(a[j]<p){int t=a[i];a[i]=a[j];a[j]=t;i++;}
int t=a[i];a[i]=a[r];a[r]=t;qs(a,l,i-1);qs(a,i+1,r);}
"""

# ad: (kaynak, girdi şablonu, zaman, bellek)
PROGRAMS = {
    "constant": ("int main(void){int n;scanf(\"%d\",&n);printf(\"%d\",n*2);return 0;}", "{n}", "O(1)", "O(1)"),
    "digits": ("int main(void){int n,c=0;scanf(\"%d\",&n);while(n){n/=10;c++;}printf(\"%d\",c);return 0;}", "{n}", "O(log n)", "O(1)"),
    "halving": ("int main(void){int n,c=0;scanf(\"%d\",&n);while(n>1){n/=2;c++;}printf(\"%d\",c);return 0;}", "{n}", "O(log n)", "O(1)"),
    "sum": ("int main(void){int n;long s=0;scanf(\"%d\",&n);for(int i=1;i<=n;i++)s+=i;printf(\"%ld\",s);return 0;}", "{n}", "O(n)", "O(1)"),
    "streaming sum": ("int main(void){int n,x,s=0;scanf(\"%d\",&n);for(int i=0;i<n;i++){scanf(\"%d\",&x);s+=x;}printf(\"%d\",s);return 0;}", "{n}\n{dizi}", "O(n)", "O(1)"),
    "linear recursion": ("int f(int n){if(n<=0)return 0;return 1+f(n-1);}int main(void){int n;scanf(\"%d\",&n);printf(\"%d\",f(n));return 0;}", "{n}", "O(n)", "O(n)"),
    "loop calling linear function": ("int g(int n){int s=0;for(int i=0;i<n;i++)s++;return s;}int main(void){int n,s=0;scanf(\"%d\",&n);for(int i=0;i<n;i++)s+=g(n);printf(\"%d\",s);return 0;}", "{n}", "O(n^2)", "O(1)"),
    "cubic": ("int main(void){int n,s=0;scanf(\"%d\",&n);for(int i=0;i<n;i++)for(int j=0;j<n;j++)for(int k=0;k<n;k++)s++;printf(\"%d\",s);return 0;}", "{n}", "O(n^3)", "O(1)"),
    "naive fibonacci": ("int f(int n){if(n<2)return n;return f(n-1)+f(n-2);}int main(void){int n;scanf(\"%d\",&n);printf(\"%d\",f(n));return 0;}", "{n}", "O(2^n)", "O(n)"),
    "matrix": ("int main(void){int n;scanf(\"%d\",&n);int*m=malloc((size_t)n*n*sizeof(int));if(!m)return 1;for(int i=0;i<n;i++)for(int j=0;j<n;j++)m[i*n+j]=i;printf(\"%d\",m[0]);return 0;}", "{n}", "O(n^2)", "O(n^2)"),
    "binary search": ("int main(void){" + READ_FIXED + "int x,l=0,h=n-1,r=-1;scanf(\"%d\",&x);while(l<=h){int m=(l+h)/2;if(a[m]==x){r=m;break;}if(a[m]<x)l=m+1;else h=m-1;}printf(\"%d\",r);return 0;}", "{n}\n{sirali}\n{x}", "O(log n)", "O(1)"),
    "linear search": ("int main(void){" + READ_FIXED + "int x,r=-1;scanf(\"%d\",&x);for(int i=0;i<n;i++)if(a[i]==x){r=i;break;}printf(\"%d\",r);return 0;}", "{n}\n{sirali}\n{x}", "O(n)", "O(1)"),
    "bubble sort": ("int main(void){" + READ_FIXED + "for(int i=0;i<n;i++)for(int j=0;j<n-i-1;j++)if(a[j]>a[j+1]){int t=a[j];a[j]=a[j+1];a[j+1]=t;}for(int i=0;i<n;i++)printf(\"%d \",a[i]);return 0;}", "{n}\n{dizi}", "O(n^2)", "O(1)"),
    "small fixed array": ("int main(void){int a[100];int n;scanf(\"%d\",&n);for(int i=0;i<n;i++)scanf(\"%d\",&a[i]);for(int i=0;i<n;i++)for(int j=0;j<n-i-1;j++)if(a[j]>a[j+1]){int t=a[j];a[j]=a[j+1];a[j+1]=t;}printf(\"%d\",a[0]);return 0;}", "{n}\n{dizi}", "O(n^2)", "O(1)"),
    "merge sort": (MERGE + "int main(void){" + READ + "ms(a,0,n-1);for(int i=0;i<n;i++)printf(\"%d \",a[i]);free(a);return 0;}", "{n}\n{dizi}", "O(n log n)", "O(n)"),
    "quick sort": (QUICK + "int main(void){" + READ_FIXED + "qs(a,0,n-1);for(int i=0;i<n;i++)printf(\"%d \",a[i]);return 0;}", "{n}\n{dizi}", "O(n log n)", "O(log n)"),
    "library qsort": ("int c(const void*x,const void*y){return *(int*)x-*(int*)y;}int main(void){" + READ + "qsort(a,n,sizeof(int),c);for(int i=0;i<n;i++)printf(\"%d \",a[i]);return 0;}", "{n}\n{dizi}", "O(n log n)", "O(n)"),
    "palindrome": ("int main(void){static char s[70000];int ok=1;scanf(\"%s\",s);int n=strlen(s);for(int i=0;i<n/2;i++)if(s[i]!=s[n-1-i]){ok=0;break;}printf(\"%d\",ok);return 0;}", "{metin}", "O(n)", "O(1)"),
}


class ComplexityMeterTests(unittest.TestCase):
    def test_infers_input_template_from_test_cases(self):
        def infer(*inputs):
            return infer_input_template([{"input_text": text} for text in inputs])

        self.assertEqual(infer("3\n", "10"), "{n}")
        self.assertEqual(infer("3\r\n5 1 2", "2\n9 4"), "{n}\n{dizi}")
        self.assertEqual(infer("3\n1 2 5\n2", "2\n4 9\n4"), "{n}\n{sirali}\n{x}")
        self.assertEqual(infer("kayak"), "{metin}")
        self.assertEqual(infer(""), "")

    @unittest.skipIf(_find_compiler() is None, "GCC/Clang is not installed")
    def test_measures_known_algorithms(self):
        for name, (source, template, time_class, space_class) in PROGRAMS.items():
            with self.subTest(name):
                result = compile_and_run(
                    HEAD + source, [], complexity_input=template
                )
                self.assertTrue(result["compile_success"], result["compile_output"])
                self.assertEqual(result["analysis_method"], "measured")
                self.assertEqual(
                    (result["time_complexity"], result["space_complexity"]),
                    (time_class, space_class),
                    result["measurements"],
                )
                self.assertGreaterEqual(result["measurements"][-1]["time_ms"], 0)

    @unittest.skipIf(_find_compiler() is None, "GCC/Clang is not installed")
    def test_windows_newlines_in_expected_output_are_ignored(self):
        result = compile_and_run(
            HEAD + "int main(void){printf(\"1\\n2\\n\");return 0;}",
            [{"input_text": "", "expected_output": "1\r\n2"}],
        )
        self.assertEqual(result["test_passed"], 1)

    @unittest.skipIf(_find_compiler() is None, "GCC/Clang is not installed")
    def test_compile_errors_do_not_expose_the_temporary_folder(self):
        result = compile_and_run("int main(void){ int x = ; }", [])
        self.assertFalse(result["compile_success"])
        self.assertIn("submission.c:1:", result["compile_output"])
        self.assertNotIn("examflow-c-", result["compile_output"])

    def test_rejects_underscore_popen(self):
        result = compile_and_run(
            'int main(void){_popen("calc","r");return 0;}', []
        )
        self.assertIn("popen", result["compile_output"])
        self.assertFalse(result["compile_success"])


if __name__ == "__main__":
    unittest.main()

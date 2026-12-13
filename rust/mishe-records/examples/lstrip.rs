//! Differential harness for `pytxt::lstrip`: read a JSON array of strings on
//! stdin, print a JSON array of their left strips, to compare against CPython's
//! `str.lstrip()` (fuzz driver in the rust-plan artifacts). Not a binary.
use std::io::Read;

fn main() {
    let mut input = String::new();
    std::io::stdin().read_to_string(&mut input).expect("stdin");
    let cases: Vec<String> = serde_json::from_str(&input).expect("cases");
    let out: Vec<&str> = cases.iter().map(|case| mishe_records::pytxt::lstrip(case)).collect();
    println!("{}", serde_json::to_string(&out).expect("json"));
}

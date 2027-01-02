//! Evaluates the rules of one framework on one input document: `katra-rule-engine <framework>`. It
//! reads one JSON object on stdin, with the text of the Rego file as `rules` and the document as
//! `input`. It writes the value of `data.katra.<framework>.answer` as JSON on stdout. Each fault
//! ends it with an exit code that is not 0, and no value.
//!
//! The Rego file is untrusted. `allow` checks each part of it before the evaluation, and `memory`
//! limits what the evaluation allocates. The program opens no file: `katra.rego_rules` runs it under
//! the seccomp launcher of `katra.sandbox`. On Linux it must be static, because the filter refuses
//! the opens of the dynamic loader.
mod allow;
mod memory;

use regorus::{Engine, Value};

#[cfg(all(target_os = "linux", not(target_feature = "crt-static")))]
compile_error!("build with: cargo rustc --release --locked -- -C target-feature=+crt-static");

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let framework = std::env::args().nth(1).ok_or("no framework")?;
    let package = format!("data.katra.{framework}");
    let request = Value::from_json_str(&std::io::read_to_string(std::io::stdin())?)?;
    let mut engine = Engine::new();
    engine.set_strict_builtin_errors(true);
    let found = engine.add_policy("rules.rego".into(), request["rules"].as_string()?.to_string())?;
    if found != package {
        return Err(format!("the package is {found} and not {package}").into());
    }
    for module in engine.get_modules() {
        allow::module(module)?;
    }
    engine.set_input(request["input"].clone());
    // The text of an error can quote a value of the document, so only its place leaves the program.
    let rows = engine.eval_query(format!("{package}.answer"), false).map_err(|fault| {
        let text = fault.to_string();
        let place = text.lines().find(|line| line.starts_with("-->"));
        format!("a rule fails {}", place.unwrap_or_default())
    })?;
    let rows = rows.result;
    let answer = rows.first().and_then(|row| row.expressions.first());
    println!("{}", answer.ok_or("the rules give no answer")?.value.to_json_str()?);
    Ok(())
}

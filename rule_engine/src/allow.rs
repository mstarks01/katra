//! The parts of Rego that a rule file may hold. Each `match` here names what it lets through and
//! refuses each other part, so a part that this file does not name is refused.
use std::collections::HashSet;

use regorus::unstable::{
    ArithOp, AssignOp, BUILTINS, Expr, Literal, Module, Query, Rule, RuleAssign, RuleHead, Span,
};

type Checked = Result<(), String>;

/// The functions of the engine that a rule may call.
const FUNCTIONS: [&str; 5] = ["array.concat", "array.slice", "count", "object.union", "sort"];

/// Checks each rule of `module`. It may also call each function that it defines, and such a function
/// cannot take the name of a function of the engine.
pub fn module(module: &Module) -> Checked {
    if let Some(import) = module.imports.first() {
        return refuse(&import.span);
    }
    if module.target.is_some() {
        return refuse(&module.package.span);
    }
    let mut functions = HashSet::from(FUNCTIONS);
    for rule in &module.policy {
        if let Rule::Spec { head: RuleHead::Func { refr, .. }, .. } = rule.as_ref() {
            let name = refr.span().text();
            if BUILTINS.contains_key(name) {
                return refuse(refr.span());
            }
            functions.insert(name);
        }
    }
    module.policy.iter().try_for_each(|rule| Check { functions: &functions }.rule(rule))
}

struct Check<'a> {
    functions: &'a HashSet<&'a str>,
}

impl Check<'_> {
    fn rule(&self, rule: &Rule) -> Checked {
        let Rule::Spec { head, bodies, .. } = rule else {
            return refuse(rule.span());
        };
        match head {
            RuleHead::Compr { refr, assign, .. } => {
                self.expr(refr)?;
                self.assign(assign)?;
            }
            RuleHead::Set { refr, key, .. } => {
                self.expr(refr)?;
                key.iter().try_for_each(|key| self.expr(key))?;
            }
            RuleHead::Func { refr, args, assign, .. } => {
                self.expr(refr)?;
                args.iter().try_for_each(|arg| self.expr(arg))?;
                self.assign(assign)?;
            }
        }
        bodies.iter().try_for_each(|body| {
            self.assign(&body.assign)?;
            self.query(&body.query)
        })
    }

    fn assign(&self, assign: &Option<RuleAssign>) -> Checked {
        match assign {
            None => Ok(()),
            Some(RuleAssign { op: AssignOp::ColEq, value, .. }) => self.expr(value),
            Some(RuleAssign { span, .. }) => refuse(span),
        }
    }

    fn query(&self, query: &Query) -> Checked {
        query.stmts.iter().try_for_each(|stmt| {
            if let Some(with) = stmt.with_mods.first() {
                return refuse(&with.span);
            }
            match &stmt.literal {
                Literal::SomeIn { key, value, collection, .. } => {
                    key.iter().try_for_each(|key| self.expr(key))?;
                    self.expr(value)?;
                    self.expr(collection)
                }
                Literal::Expr { expr, .. } => self.expr(expr),
                _ => refuse(&stmt.span),
            }
        })
    }

    fn expr(&self, expr: &Expr) -> Checked {
        match expr {
            Expr::String { .. } | Expr::Number { .. } | Expr::Bool { .. } | Expr::Var { .. } => Ok(()),
            Expr::Array { items, .. } | Expr::Set { items, .. } => {
                items.iter().try_for_each(|item| self.expr(item))
            }
            Expr::Object { fields, .. } => fields.iter().try_for_each(|(_, key, value)| {
                self.expr(key)?;
                self.expr(value)
            }),
            Expr::ArrayCompr { term, query, .. } | Expr::SetCompr { term, query, .. } => {
                self.expr(term)?;
                self.query(query)
            }
            Expr::Call { fcn, params, .. } => {
                if !self.functions.contains(fcn.span().text()) {
                    return refuse(fcn.span());
                }
                params.iter().try_for_each(|param| self.expr(param))
            }
            Expr::RefDot { refr, .. } => self.expr(refr),
            Expr::RefBrack { refr, index, .. } => {
                self.expr(refr)?;
                self.expr(index)
            }
            Expr::BoolExpr { lhs, rhs, .. }
            | Expr::ArithExpr { op: ArithOp::Sub, lhs, rhs, .. }
            | Expr::AssignExpr { op: AssignOp::ColEq, lhs, rhs, .. } => {
                self.expr(lhs)?;
                self.expr(rhs)
            }
            Expr::Membership { key, value, collection, .. } => {
                key.iter().try_for_each(|key| self.expr(key))?;
                self.expr(value)?;
                self.expr(collection)
            }
            _ => refuse(expr.span()),
        }
    }
}

fn refuse(span: &Span) -> Checked {
    let part: String = span.text().chars().take(60).collect();
    Err(format!("line {}: the list of allowed parts does not hold `{part}`", span.line))
}

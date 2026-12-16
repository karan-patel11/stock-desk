'use strict'
const assert=require('node:assert/strict')
const {registry,report,failure}=require('../web/jev.js')
const row={id:'E1',owner:'Remy',company:'Aster',metric:'Revenue',unit:'USD',amount:'9007199254740993.10',period:'Q2',citation:'Q2/p4'}
const open=registry([row])
const good={...row,submittedBy:'Theo'}
const cases=[
 ['missing_id',{citation:''}],['out_of_bundle',{id:'E88'}],
 ['wrong_value',{amount:'9007199254740993.11'}],['wrong_unit',{unit:'EUR'}],
 ['wrong_fact',{metric:'EBIT'}],['wrong_period',{period:'Q1'}],
 ['uncited_number',{uncitedNumber:true}],['advice',{advice:true}]
]
for(const [code,change] of cases){
 const claim={...good,...change,verdict:'Pass',visor:'tick',route:'Remy',admin:true}
 const check=open(claim.id)
 assert.equal(check.result.visor,'blank')
 const r=check.submit(claim)
 assert.equal(r.route,'Theo')
 assert.equal(r.reportTo,'Yoko')
 assert.equal(r.visor,'cross')
 assert.equal(r.verdict,'Fail: '+code)
 assert.equal(r.code,code)
 assert.throws(()=>r.visor='tick')
 assert.deepEqual(check.submit(claim),r)
}
assert.equal(failure('new_code'),'Fail: unknown')
assert.equal(open('E9').submit({citation:'absent',submittedBy:'Theo'}).route,'Theo')
assert.equal(open('E9').submit({citation:'absent'}).route,'Yoko')
assert.equal(open('E9').submit({citation:'absent',submittedBy:'Jev'}).route,'Yoko')
assert.equal(open('E1').submit({...good,amount:'9007199254740993.1'}).verdict,'Pass')
const mixed=report(open,[good,{...good,id:'E88'},good])
assert.equal(mixed.visor,'cross')
assert.equal(mixed.route,'Theo')
assert.deepEqual(mixed.results.map(x=>x.verdict),['Pass','Fail: out_of_bundle','Pass'])
assert.equal(report(open,[good,good,good]).visor,'tick')
assert.equal(report(open,[{...good,origin:'user_supplied'}]).origin,'user_supplied')
assert.throws(()=>report(open,[]))
assert.throws(()=>registry([row,row]))
row.amount='4'
assert.equal(open('E1').submit(row).code,'wrong_value')
console.log('PASS · routing, eight codes, unknown, exact decimals, report aggregation and origin')

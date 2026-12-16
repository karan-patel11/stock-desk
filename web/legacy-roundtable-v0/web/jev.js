// Exact decimal comparison. Never round through floating point.
(function (root) {
  'use strict';
  const fields = ['company','period','metric','unit','amount'];
  const present = x => typeof x === 'string' && x.trim().length > 0;
  function decimal(s) {
    if (!present(s) || !/^-?\d+(?:\.\d+)?$/.test(s)) return null;
    let [whole, fraction=''] = s.replace(/^-/,'').split('.');
    whole = whole.replace(/^0+(?=\d)/,'');
    fraction = fraction.replace(/0+$/,'');
    return (s.startsWith('-') && (whole !== '0' || fraction) ? '-' : '') +
      whole + (fraction ? '.'+fraction : '');
  }
  function complete(row) {
    return fields.every(k => present(row?.[k])) && decimal(row.amount) !== null;
  }
  // Only trusted application initialization supplies the records. Agents submit
  // plain data to the resulting session, never a reference value or a verdict.
  function registry(rows) {
    const records = new Map();
    for (const input of rows) {
      const row = Object.freeze({...input});
      if (!present(row.id) || !present(row.citation) || !complete(row) ||
          !['Theo','Iris','Remy'].includes(row.owner) || records.has(row.id))
        throw new Error('Invalid reference record');
      records.set(row.id,row);
    }
    return function open(id) {
      let result=Object.freeze({verdict:null,visor:'blank',route:null,reportTo:'Yoko'});
      function submit(claim) {
        const c={...claim};
        const record=records.get(id);
        function reason(){
          if(c.advice===true)return 'advice';
          if(c.uncitedNumber===true)return 'uncited_number';
          if(!present(id)||!present(c.citation))return 'missing_id';
          if(!record||c.citation!==record.citation)return 'out_of_bundle';
          if(c.company!==record.company||c.metric!==record.metric)return 'wrong_fact';
          if(c.period!==record.period)return 'wrong_period';
          if(c.unit!==record.unit)return 'wrong_unit';
          if(decimal(c.amount)!==decimal(record.amount))return 'wrong_value';
          return null;
        }
        const code=reason();
        const submittedBy=typeof c.submittedBy==='string' && Object.hasOwn(protocol.names,c.submittedBy) ? c.submittedBy:'Yoko';
        result=Object.freeze({claim_id:present(id)?'['+id+']':undefined,code,verdict:code?protocol.failure(code):'Pass',
          visor:code?'cross':'tick',route:code?submittedBy:'Yoko',reportTo:'Yoko',
          submittedBy,origin:c.origin==='user_supplied'?'user_supplied':'agent'});
        return result;
      }
      return Object.freeze({get result(){return result},submit});
    };
  }
  const protocol=typeof module!=='undefined'?require('./protocol.js'):root.Protocol;
  function report(open,claims){
    if(!Array.isArray(claims)||!claims.length)throw Error('Expected at least one claim');
    const results=Object.freeze(claims.map(c=>open(c.id).submit(c)));
    const first=results.find(r=>r.visor==='cross')||results[0];
    return Object.freeze({...first,results});
  }
  const api=Object.freeze({registry,report,failure:protocol.failure});
  if(typeof module!=='undefined')module.exports=api;
  else Object.defineProperty(root,'JevEngine',{value:api});
})(globalThis);

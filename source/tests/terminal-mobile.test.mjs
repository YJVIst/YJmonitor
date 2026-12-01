import test from 'node:test';
import assert from 'node:assert/strict';
import {prefersMobileTerminal} from '../src/terminal-mobile.mjs';

test('phones and tablets keep the mobile SSH workspace in either orientation',()=>{
 for(const agent of ['iPhone','Linux; Android 15','iPad','Macintosh; Intel Mac OS X']){
  assert.equal(prefersMobileTerminal({agent,touchPoints:5,shortSide:1024}),true,agent);
 }
 assert.equal(prefersMobileTerminal({reportedMobile:true}),true);
 assert.equal(prefersMobileTerminal({coarse:true,touchPoints:2,shortSide:768}),true);
});
test('desktop SSH stays available on narrow windows and touch laptops',()=>{
 for(const env of [
  {agent:'X11',shortSide:320},
  {agent:'Windows NT 10.0',coarse:true,touchPoints:10,shortSide:768},
  {agent:'Macintosh',touchPoints:0,shortSide:800},
 ])assert.equal(prefersMobileTerminal(env),false);
});
